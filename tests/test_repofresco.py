import datetime
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import repofresco as rf

SEP = rf._SEP


def record(sha, author, date, entries=()):
    """One commit in `git log -z --numstat` NUL format. Entries are
    "added\tdeleted\tpath" strings, or ("old", "new") rename pairs."""
    out = SEP.join([sha, author, date]) + SEP
    for i, e in enumerate(entries):
        if isinstance(e, tuple):
            out += ("\n" if i == 0 else "") + "0\t0\t" + SEP \
                + e[0] + SEP + e[1] + SEP
        else:
            out += ("\n" if i == 0 else "") + e + SEP
    return out + SEP


class ParseLog(unittest.TestCase):
    def test_basic_and_binary_and_rename(self):
        text = (
            record("a" * 40, "Ada", "2025-01-06",
                   ["10\t2\tsrc/app.py", "-\t-\tlogo.png"])
            + record("b" * 40, "Ben", "2025-01-07",
                     [("src/old.py", "src/new.py")]))
        commits = rf.parse_log(text)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0]["added"], 10)
        self.assertEqual(commits[0]["files"], ["src/app.py", "logo.png"])
        self.assertEqual(commits[1]["files"], ["src/new.py"])

    def test_literal_arrow_and_brace_filenames_not_mangled(self):
        # Must-fix: a new file literally named "a => b.txt" used to
        # be hotspot-credited as "b.txt" (rename guessing), and
        # "dir/{old => new}/f" as "dir/new/f". Under -z a rename is
        # separate old/new tokens, so literals stay literal — and a
        # real rename (must-stay-clean) still credits the new path.
        text = record("d" * 40, "Ada", "2025-01-06",
                      ["1\t0\ta => b.txt",
                       "1\t0\tdir/{old => new}/f.txt",
                       ("old name.txt", "new name.txt")])
        self.assertEqual(rf.parse_log(text)[0]["files"],
                         ["a => b.txt", "dir/{old => new}/f.txt",
                          "new name.txt"])

    def test_raw_special_and_non_ascii_paths(self):
        # -z paths arrive raw: tab/newline/quote/CJK need no
        # C-unquoting and must survive byte-for-byte.
        text = record("d" * 40, "Ada", "2025-01-06",
                      ["1\t0\ttab\tname.txt",
                       "1\t0\tnew\nline.txt",
                       '1\t0\tquote"name.txt',
                       "1\t0\t\u8aaa\u660e\u6587\u4ef6.md"])
        self.assertEqual(rf.parse_log(text)[0]["files"],
                         ["tab\tname.txt", "new\nline.txt",
                          'quote"name.txt', "\u8aaa\u660e\u6587\u4ef6.md"])

    def test_separator_bytes_in_author_do_not_drop_commit(self):
        # Must-fix: an author name containing \x1f (the old field
        # separator) shifted every field and the commit vanished —
        # a one-commit repo then falsely reported "no commits yet".
        text = record("e" * 40, "Ad\x1fa", "2025-01-06",
                      ["1\t0\tf.txt"])
        commits = rf.parse_log(text)
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["files"], ["f.txt"])
        svg = rf.render_svg("t", rf.compute_stats(commits))
        ET.fromstring(svg)
        self.assertIn("Ad a", svg)  # control shown as space

    def test_out_of_range_years_clamped_not_dropped(self):
        # Must-fix: year-10000 author dates were dropped (false
        # "no commits yet"); must-stay-clean: a real leap day and
        # ordinary dates parse exactly.
        for raw, want in [("10000-01-01", "9999-01-01"),
                          ("0000-06-15", "0001-06-15"),
                          ("2024-02-29", "2024-02-29"),
                          ("2025-01-06", "2025-01-06")]:
            commits = rf.parse_log(record("f" * 40, "Ada", raw))
            self.assertEqual(str(commits[0]["date"]), want, raw)

    def test_garbage_and_bad_dates_skipped(self):
        self.assertEqual(rf.parse_log(""), [])
        self.assertEqual(
            rf.parse_log(record("c" * 40, "Ada", "not-a-date")), [])


class Stats(unittest.TestCase):
    def commits(self):
        mk = lambda d, a, f: {"sha": "x", "author": a,
                              "date": datetime.date.fromisoformat(d),
                              "subject": "s", "files": f,
                              "added": 3, "deleted": 1}
        return [mk("2025-01-06", "Ada", ["a.py", "b.py"]),
                mk("2025-01-07", "Ada", ["a.py"]),
                mk("2025-01-08", "Ben", ["a.py", "a.py"]),
                mk("2025-01-20", "Ben", [])]

    def test_totals_authors_hotspots_streak(self):
        s = rf.compute_stats(self.commits())
        self.assertEqual(s["total"], 4)
        self.assertEqual(s["active_days"], 4)
        self.assertEqual(s["longest_streak"], 3)
        self.assertEqual(s["authors"][0][1], 2)
        # a.py credited once per commit even if listed twice
        self.assertEqual(dict(s["hotspots"])["a.py"], 3)
        self.assertEqual((s["added"], s["deleted"]), (12, 4))

    def test_rhythm_weekly_keeps_empty_weeks(self):
        label, buckets = rf.compute_stats(self.commits())["rhythm"]
        self.assertEqual(label, "commits per week")
        self.assertEqual([c for _, c in buckets], [3, 0, 1])

    def test_rhythm_monthly_for_long_history(self):
        mk = lambda d: {"sha": "x", "author": "A",
                        "date": datetime.date.fromisoformat(d),
                        "subject": "s", "files": [], "added": 0,
                        "deleted": 0}
        label, buckets = rf.compute_stats(
            [mk("2023-01-15"), mk("2025-03-02")])["rhythm"]
        self.assertEqual(label, "commits per month")
        self.assertEqual(len(buckets), 27)  # Jan 2023 .. Mar 2025
        self.assertEqual(buckets[0][1], 1)
        self.assertEqual(buckets[-1][1], 1)

    def test_rhythm_outlier_timestamps_do_not_crash_or_stretch(self):
        # One imported 1970 commit or clock-skewed far-future date
        # used to stretch the chart to hundreds of invisible monthly
        # bars — and a year-9999 date crashed with OverflowError.
        mk = lambda d: {"sha": "x", "author": "A",
                        "date": datetime.date.fromisoformat(d),
                        "subject": "s", "files": [], "added": 0,
                        "deleted": 0}
        for dates in [["1970-01-01", "2025-06-01"],
                      ["2020-01-01", "9999-12-31"],
                      ["0001-01-01", "9999-12-31"]]:
            label, buckets = rf.compute_stats(
                [mk(d) for d in dates])["rhythm"]
            self.assertLessEqual(len(buckets), 120, dates)
            self.assertEqual(sum(c for _, c in buckets), 2, dates)
            ET.fromstring(rf.render_svg(
                "t", rf.compute_stats([mk(d) for d in dates])))
        label, buckets = rf.compute_stats(
            [mk("2005-03-01"), mk("2025-03-01")])["rhythm"]
        self.assertEqual(label, "commits per year")
        self.assertEqual(len(buckets), 21)


class Render(unittest.TestCase):
    def test_valid_xml_and_escaping(self):
        commits = rf.demo_commits()
        for c in commits:
            c["author"] = '<script>alert("x")</script>'
        svg = rf.render_svg('a<b> & "c"', rf.compute_stats(commits))
        ET.fromstring(svg)  # raises if malformed
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)
        self.assertIn('width="1200"', svg)

    def test_control_chars_and_title_escaping(self):
        # A control character in --title/author must not produce
        # invalid XML, and the title must be escaped exactly once.
        svg = rf.render_svg("a\x0bb<c> & d",
                            rf.compute_stats(rf.demo_commits()))
        ET.fromstring(svg)
        self.assertNotIn("\x0b", svg)
        self.assertIn("a b&lt;c&gt; &amp; d", svg)
        self.assertNotIn("&amp;lt;", svg)

    def test_wide_glyphs_truncate_by_display_width(self):
        long_cjk = "\u738b" * 40
        out = rf._truncate(long_cjk, 34)
        self.assertLessEqual(rf._display_width(out), 34)
        self.assertTrue(out.endswith("\u2026"))
        self.assertEqual(rf._truncate("short", 34), "short")

    def test_surrogate_and_bidi_title_do_not_crash_or_spoof(self):
        # Must-fix: a non-UTF-8 --title (lone surrogate via argv)
        # crashed the write with a traceback; a bidi override in a
        # title/author reordered the rendered text. Must-stay-clean:
        # ZWJ emoji sequences survive untouched.
        svg = rf.render_svg("bad\udcfftitle \u202egnp \U0001f468\u200d\U0001f469",
                            rf.compute_stats(rf.demo_commits()))
        ET.fromstring(svg)
        svg.encode("utf-8")  # must not raise
        self.assertNotIn("\u202e", svg)
        self.assertIn("\u200d", svg)
        self.assertIn("\ufffd", svg)

    def test_wide_title_squeezed_short_title_untouched(self):
        stats = rf.compute_stats(rf.demo_commits())
        self.assertIn("textLength", rf.render_svg("W" * 44, stats))
        self.assertNotIn("textLength",
                         rf.render_svg("demo-repository", stats))

    def test_lines_card_never_truncates_digits(self):
        # Must-fix: "+20,987,654,130 /…" hid the deleted count.
        commits = rf.demo_commits()
        for c in commits:
            c["added"], c["deleted"] = 123456789, 987654321
        svg = rf.render_svg("t", rf.compute_stats(commits))
        self.assertIn("20,987,654,130", svg)
        self.assertIn("167,901,234,570", svg)
        self.assertNotIn("/\u2026", svg)

    def test_combining_and_joiner_width(self):
        self.assertEqual(rf._display_width("e\u0301" * 20), 20)
        fam = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
        self.assertLessEqual(rf._display_width(rf._truncate(fam * 10, 34)), 34)
        self.assertNotIn("\u200d\u2026", rf._truncate(fam * 10, 34))

    def test_demo_is_deterministic(self):
        a = rf.render_svg("demo", rf.compute_stats(rf.demo_commits()))
        b = rf.render_svg("demo", rf.compute_stats(rf.demo_commits()))
        self.assertEqual(a, b)


class Cli(unittest.TestCase):
    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..", "repofresco.py"),
             *args], capture_output=True, text=True, cwd=cwd)

    def test_demo_writes_svg(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "poster.svg")
            proc = self.run_cli("--demo", "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ET.parse(out)

    def test_not_a_repo_and_missing_dir_fail_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            proc = self.run_cli(td, "-o", os.path.join(td, "x.svg"))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("not a git repository", proc.stderr)
            proc = self.run_cli(os.path.join(td, "nope"))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no such directory", proc.stderr)

    def test_empty_repo_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init", "-q", td], check=True)
            proc = self.run_cli(td)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no commits", proc.stderr)

    def _make_repo(self, td, commits=3):
        env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                   GIT_AUTHOR_EMAIL="ada@example.com",
                   GIT_COMMITTER_NAME="Ada",
                   GIT_COMMITTER_EMAIL="ada@example.com")
        subprocess.run(["git", "init", "-q", td], check=True, env=env)
        for i in range(commits):
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write(f"{i}\n")
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm", f"c{i}"],
                           check=True, env=env)
        return env

    def test_shallow_clone_warns_and_poster_is_labelled(self):
        # A shallow poster's "first commit" is not the project's;
        # it must not silently present truncated history as whole.
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            os.mkdir(src)
            self._make_repo(src, commits=5)
            shallow = os.path.join(td, "shallow")
            subprocess.run(["git", "clone", "-q", "--depth", "2",
                            "file://" + src, shallow], check=True)
            out = os.path.join(td, "poster.svg")
            proc = self.run_cli(shallow, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("shallow clone", proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("history truncated", fh.read())
            # The full clone gets no such warning.
            proc = self.run_cli(src, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("shallow", proc.stderr)

    def test_orphan_branch_does_not_claim_repo_is_empty(self):
        with tempfile.TemporaryDirectory() as td:
            env = self._make_repo(td)
            subprocess.run(["git", "-C", td, "checkout", "-q",
                            "--orphan", "fresh"], check=True, env=env)
            proc = self.run_cli(td)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("other branches", proc.stderr)
            self.assertNotIn("no commits yet", proc.stderr)

    def test_non_ascii_repo_end_to_end(self):
        # Chinese author + filename: no octal escape soup on poster.
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ,
                       GIT_AUTHOR_NAME="\u738b\u5c0f\u660e",
                       GIT_AUTHOR_EMAIL="a@example.com",
                       GIT_COMMITTER_NAME="\u738b\u5c0f\u660e",
                       GIT_COMMITTER_EMAIL="a@example.com")
            subprocess.run(["git", "init", "-q", td], check=True, env=env)
            name = "\u8aaa\u660e\u6587\u4ef6.md"
            with open(os.path.join(td, name), "w") as fh:
                fh.write("hi\n")
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm", "init"],
                           check=True, env=env)
            out = os.path.join(td, "poster.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn(name, svg)
            self.assertIn("\u738b\u5c0f\u660e", svg)
            self.assertNotIn("\\346", svg)

    def test_real_repo_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True, env=env)
            with open(os.path.join(td, "hello.txt"), "w") as fh:
                fh.write("hello\n")
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm", "init"],
                           check=True, env=env)
            out = os.path.join(td, "poster.svg")
            proc = self.run_cli(td, "-o", out, "--title", "hello-repo")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn("hello-repo", svg)
            self.assertIn("hello.txt", svg)
            self.assertIn("Ada", svg)

    def test_title_is_repo_name_not_where_you_stand(self):
        # First contact: run from a subdirectory, pass the .git dir,
        # or point at a bare clone — the poster must still be titled
        # with the project name, not "deep" / ".git" / "myproj.git".
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "myproj")
            os.makedirs(os.path.join(proj, "src", "deep"))
            env = self._make_repo(proj)
            out = os.path.join(td, "p.svg")
            for repo_arg, cwd in [
                    (os.path.join(proj, "src", "deep"), None),
                    (None, os.path.join(proj, "src")),
                    (os.path.join(proj, ".git"), None)]:
                args = ([repo_arg] if repo_arg else []) + ["-o", out]
                proc = self.run_cli(*args, cwd=cwd)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(out, encoding="utf-8") as fh:
                    self.assertIn("<title>myproj ", fh.read())
            bare = os.path.join(td, "myproj.git")
            subprocess.run(["git", "clone", "-q", "--bare", proj, bare],
                           check=True, env=env)
            proc = self.run_cli(bare, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("<title>myproj ", fh.read())

    def test_demo_with_repo_is_an_error_not_a_fake_poster(self):
        # --demo plus a repo used to silently render synthetic data;
        # abbreviated flags silently worked too. Both now exit 2,
        # and a typo'd flag suggests the intended one.
        with tempfile.TemporaryDirectory() as td:
            proc = self.run_cli("--demo", td, "-o",
                                os.path.join(td, "p.svg"))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("takes no REPO", proc.stderr)
            proc = self.run_cli("--dem")
            self.assertEqual(proc.returncode, 2)
            proc = self.run_cli("--titel", "x")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("did you mean --title?", proc.stderr)
            proc = self.run_cli("--demo", "--title", "   ",
                                "-o", os.path.join(td, "p.svg"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(os.path.join(td, "p.svg"), encoding="utf-8") as fh:
                self.assertIn("<title>demo-repository ", fh.read())

    def test_path_errors_say_what_to_do_next(self):
        with tempfile.TemporaryDirectory() as td:
            a_file = os.path.join(td, "f.txt")
            with open(a_file, "w") as fh:
                fh.write("hi")
            proc = self.run_cli(a_file)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("is a file", proc.stderr)
            proc = self.run_cli("--demo", "-o", td)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("that is a directory", proc.stderr)
            proc = self.run_cli("--demo", "-o",
                                os.path.join(td, "no", "p.svg"))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("does not exist", proc.stderr)
            self.assertNotIn("Errno", proc.stderr)
            proc = self.run_cli("--demo", "-o", "")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--output needs a path", proc.stderr)

    def test_mailmap_merges_renamed_author(self):
        # A .mailmap is the standard fix for "same person, two
        # names"; ignoring it counted the maintainer twice.
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Old Name",
                       GIT_AUTHOR_EMAIL="old@example.com",
                       GIT_COMMITTER_NAME="Old Name",
                       GIT_COMMITTER_EMAIL="old@example.com")
            subprocess.run(["git", "init", "-q", td], check=True, env=env)
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write("a\n")
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm", "one"],
                           check=True, env=env)
            with open(os.path.join(td, ".mailmap"), "w") as fh:
                fh.write("New Name <new@example.com> "
                         "Old Name <old@example.com>\n")
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            env2 = dict(env, GIT_AUTHOR_NAME="New Name",
                        GIT_AUTHOR_EMAIL="new@example.com",
                        GIT_COMMITTER_NAME="New Name",
                        GIT_COMMITTER_EMAIL="new@example.com")
            subprocess.run(["git", "-C", td, "commit", "-qm", "two"],
                           check=True, env=env2)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn("New Name", svg)
            self.assertNotIn("Old Name", svg)

    def test_hostile_names_end_to_end(self):
        # Literal-arrow filename, separator bytes in author and
        # subject: the poster must show the real file and author.
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ad\x1fa",
                       GIT_AUTHOR_EMAIL="a@example.com",
                       GIT_COMMITTER_NAME="Ad\x1fa",
                       GIT_COMMITTER_EMAIL="a@example.com")
            subprocess.run(["git", "init", "-q", td], check=True, env=env)
            try:
                with open(os.path.join(td, "a => b.txt"), "w") as fh:
                    fh.write("hi\n")
                literal = True
            except OSError:
                # ">" is not a legal Windows filename; the parse
                # tests cover the literal name, here the hostile
                # author/subject are the point.
                with open(os.path.join(td, "plain.txt"), "w") as fh:
                    fh.write("hi\n")
                literal = False
            subprocess.run(["git", "-C", td, "add", "."], check=True,
                           env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm",
                            "hi\x1ethere"], check=True, env=env)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            ET.fromstring(svg)
            if literal:
                self.assertIn("a =&gt; b.txt", svg)
            self.assertIn("Ad a", svg)

    def test_dubious_ownership_is_not_called_not_a_repo(self):
        # git refuses repos owned by another user; the error must
        # name the real cause and the safe.directory fix.
        fake = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="",
            stderr="fatal: detected dubious ownership in repository "
                   "at '/srv/proj'\nTo add an exception...")
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rf.subprocess, "run",
                                   return_value=fake):
                with self.assertRaises(rf.RepoFrescoError) as ctx:
                    rf.read_history(td)
            self.assertIn("dubious ownership", str(ctx.exception))
            self.assertIn("safe.directory", str(ctx.exception))


class ReleaseHygiene(unittest.TestCase):
    def test_huge_title_truncated_everywhere(self):
        svg = rf.render_svg("X" * 5000, rf.compute_stats(rf.demo_commits()))
        self.assertNotIn("X" * 100, svg)
        ET.fromstring(svg)

    def test_no_placeholders_or_secrets_in_tree(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        bad = ["OWN" + "ER/", "gh" + "p_", "github" + "_pat_",
               "BEGIN RSA" + " PRIVATE", "BEGIN OPENSSH" + " PRIVATE"]
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d not in ("__pycache__", ".git")]
            for name in filenames:
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
                for needle in bad:
                    self.assertNotIn(needle, text, path)


if __name__ == "__main__":
    unittest.main()
