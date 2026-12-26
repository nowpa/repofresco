import datetime
import os
import re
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
    out = SEP.join([sha, author, "a@example.com", date]) + SEP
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

    def test_wide_title_shrinks_font_short_title_untouched(self):
        # Font-size shrink, not textLength: some SVG renderers
        # ignore textLength and would overflow the poster.
        stats = rf.compute_stats(rf.demo_commits())
        wide = rf.render_svg("W" * 44, stats)
        self.assertIn('font-size="22"', wide)
        self.assertNotIn("textLength", wide)
        self.assertIn('font-size="44"',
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
    def run_cli(self, *args, cwd=None, env=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..", "repofresco.py"),
             *args], capture_output=True, text=True, cwd=cwd,
            env=env)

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
                svg = fh.read()
            self.assertIn("history truncated", svg)
            # Boundary commit must not inflate counts: git diffs
            # it against the empty tree, so without exclusion
            # LINES would read +2 and f.txt would count twice.
            self.assertIn("+1 / \u22121", svg)
            self.assertIn("f.txt (1)", svg)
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
            self.assertIn("other refs", proc.stderr)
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
                    self.assertIn("<title id=\"poster-title\">myproj ", fh.read())
            bare = os.path.join(td, "myproj.git")
            subprocess.run(["git", "clone", "-q", "--bare", proj, bare],
                           check=True, env=env)
            proc = self.run_cli(bare, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("<title id=\"poster-title\">myproj ", fh.read())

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
                self.assertIn("<title id=\"poster-title\">demo-repository ", fh.read())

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
            self.assertIn("not a regular file", proc.stderr)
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
        def fake_run(cmd, cap, timeout, err_out=None):
            if err_out is not None:
                err_out.append(
                    b"fatal: detected dubious ownership in "
                    b"repository at '/srv/proj'\n")
            return 128, b"", False
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rf, "_run_capped",
                                   side_effect=fake_run):
                with self.assertRaises(rf.RepoFrescoError) as ctx:
                    rf.read_history(td)
            self.assertIn("dubious ownership", str(ctx.exception))
            self.assertIn("safe.directory", str(ctx.exception))


class ReleaseHygiene(unittest.TestCase):
    def test_huge_title_truncated_everywhere(self):
        svg = rf.render_svg("X" * 5000, rf.compute_stats(rf.demo_commits()))
        self.assertNotIn("X" * 250, svg)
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


class Hardening(unittest.TestCase):
    """A/B/C audit tickets: trust boundary, scope honesty, and
    bounded memory. Each must-fix pairs with a must-stay-clean."""

    def mk(self, author="Ada", day="2025-01-06", files=(),
           renames=(), added=1, deleted=0, sha="x"):
        return {"sha": sha, "author": author, "email": "",
                "date": datetime.date.fromisoformat(day),
                "subject": "", "files": list(files),
                "renames": list(renames), "added": added,
                "deleted": deleted}

    def test_git_env_scrubbed_and_config_pinned(self):
        with mock.patch.dict(os.environ,
                             {"GIT_DIR": "/elsewhere/.git",
                              "GIT_WORK_TREE": "/elsewhere",
                              "GIT_CONFIG_COUNT": "1"}):
            env = rf._git_env()
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_WORK_TREE", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
        self.assertEqual(env["GIT_NO_REPLACE_OBJECTS"], "1")
        cmd = " ".join(rf._log_command("."))
        self.assertNotIn("--cc", cmd)  # evil pass only, see below
        for pin in ["log.showSignature=false", "diff.renames=true",
                    "log.mailmap=true", "protocol.allow=never",
                    "--no-textconv", "--no-ext-diff",
                    "--find-renames"]:
            self.assertIn(pin, cmd)

    def test_missing_objects_never_fetch(self):
        with tempfile.TemporaryDirectory() as td:
            exc = rf._classify_log_failure(
                td, "fatal: unable to read 0123abcd\n")
            self.assertIn("never fetches", str(exc))
            self.assertIn("partial", str(exc))

    def test_rename_chain_is_one_hotspot_recreated_file_is_not(self):
        # Newest first: c.txt today, renamed b->c, renamed a->b,
        # created as a.txt. One hotspot with 4 touches.
        commits = [
            self.mk(day="2025-01-09", files=["c.txt"]),
            self.mk(day="2025-01-08", files=["c.txt"],
                    renames=[("b.txt", "c.txt")]),
            self.mk(day="2025-01-07", files=["b.txt"],
                    renames=[("a.txt", "b.txt")]),
            self.mk(day="2025-01-06", files=["a.txt"]),
        ]
        stats = rf.compute_stats(commits)
        self.assertEqual(stats["hotspots"], [("c.txt", 4)])
        # Must-stay-clean: a new a.txt created after the rename
        # is a different file and keeps its own count.
        commits.insert(0, self.mk(day="2025-01-10",
                                  files=["a.txt"]))
        stats = rf.compute_stats(commits)
        self.assertEqual(dict(stats["hotspots"]),
                         {"c.txt": 4, "a.txt": 1})

    def test_nfc_nfd_author_merges_non_utf8_stays_distinct(self):
        nfc = "Caf\u00e9"
        nfd = "Cafe\u0301"
        stats = rf.compute_stats([self.mk(author=nfc),
                                  self.mk(author=nfd)])
        self.assertEqual(stats["author_count"], 1)
        stats = rf.compute_stats(
            [self.mk(author="Ad\udcff"),
             self.mk(author="Ad\udcfe")])
        self.assertEqual(stats["author_count"], 2)
        self.assertTrue(stats["non_utf8_labels"])
        svg = rf.render_svg("t", stats)
        ET.fromstring(svg)
        svg.encode("utf-8")

    def test_long_labels_bounded_but_distinct(self):
        a = "x" * 5000 + "A"
        b = "x" * 5000 + "B"
        stats = rf.compute_stats([self.mk(author=a),
                                  self.mk(author=b)])
        self.assertEqual(stats["author_count"], 2)
        for label, _ in stats["authors"]:
            self.assertLessEqual(len(label), 256)

    def test_author_dates_bucketed_by_utc_not_local(self):
        # 2025-01-02T00:30+14:00 is 2025-01-01 in UTC and
        # happened before 2025-01-01T12:00-12:00 (= Jan 2 UTC);
        # local dates alone would invert earliest/latest.
        import datetime as dt
        early = int(dt.datetime(2025, 1, 2, 0, 30,
                                tzinfo=dt.timezone(
                                    dt.timedelta(hours=14))
                                ).timestamp())
        late = int(dt.datetime(2025, 1, 1, 12, 0,
                               tzinfo=dt.timezone(
                                   dt.timedelta(hours=-12))
                               ).timestamp())
        self.assertLess(early, late)
        commits = rf.parse_log(
            record("a" * 40, "Ada", str(late))
            + record("b" * 40, "Ada", str(early)))
        stats = rf.compute_stats(commits)
        self.assertEqual(str(stats["first"]), "2025-01-01")
        self.assertEqual(str(stats["last"]), "2025-01-02")

    def test_token_reader_caps_huge_token(self):
        import io
        import queue as queue_mod
        q = queue_mod.Queue()
        payload = b"x" * (rf._TOKEN_CAP + 5000) + b"\x00ok\x00"
        rf._token_reader(io.BytesIO(payload), q)
        first, second, end = q.get(), q.get(), q.get()
        self.assertLessEqual(len(first), rf._TOKEN_CAP + 16)
        self.assertIn("#", first)
        self.assertEqual(second, "ok")
        self.assertIsNone(end)

    def test_hotspot_tail_truncation_and_collision_hash(self):
        stats = rf.compute_stats(rf.demo_commits())
        tail = "src/" + "deep/" * 12 + "same.py"
        stats["hotspots"] = [("alpha/" + tail, 5),
                             ("omega/" + tail, 3)]
        svg = rf.render_svg("t", stats)
        self.assertIn("same.py", svg)  # tail kept, not head
        import re
        self.assertEqual(
            len(re.findall(r" #\d \(", svg)), 2)

    def run_cli(self, *args, cwd=None, env=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True, cwd=cwd, env=env)

    def make_repo(self, td, commits=2):
        env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                   GIT_AUTHOR_EMAIL="ada@example.com",
                   GIT_COMMITTER_NAME="Ada",
                   GIT_COMMITTER_EMAIL="ada@example.com")
        subprocess.run(["git", "init", "-q", td], check=True,
                       env=env)
        for i in range(commits):
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write(f"{i}\n")
            subprocess.run(["git", "-C", td, "add", "."],
                           check=True, env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm",
                            f"c{i}"], check=True, env=env)
        return env

    def test_git_dir_env_cannot_hijack_repo_argument(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            os.mkdir(src)
            self.make_repo(src)
            empty = os.path.join(td, "empty")
            os.mkdir(empty)
            env = dict(os.environ,
                       GIT_DIR=os.path.join(src, ".git"),
                       GIT_WORK_TREE=src)
            proc = self.run_cli(empty, "-o",
                                os.path.join(td, "x.svg"),
                                env=env)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("not a git repository", proc.stderr)
            # Empty and dash REPO get hints, not silent cwd.
            proc = self.run_cli("")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("must not be empty", proc.stderr)
            proc = self.run_cli("-")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("stdout", proc.stderr)

    def test_replace_refs_ignored_and_other_branches_labelled(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td, commits=2)
            subprocess.run(["git", "-C", td, "replace", "HEAD",
                            "HEAD~1"], check=True, env=env)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("(2 commits,", proc.stdout)
            subprocess.run(["git", "-C", td, "replace", "-d",
                            "HEAD"], check=True, env=env)
            subprocess.run(["git", "-C", td, "checkout", "-qb",
                            "feature", "HEAD~1"], check=True,
                           env=env)
            with open(os.path.join(td, "g.txt"), "w") as fh:
                fh.write("g\n")
            subprocess.run(["git", "-C", td, "add", "."],
                           check=True, env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm",
                            "feature-only"], check=True, env=env)
            subprocess.run(["git", "-C", td, "checkout", "-q",
                            "-"], check=True, env=env)
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("not reachable from HEAD", proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("HEAD history only", fh.read())

    def test_linked_worktree_title_is_main_repo(self):
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "main-proj")
            os.mkdir(proj)
            env = self.make_repo(proj, commits=1)
            wt = os.path.join(td, "wt-feature")
            subprocess.run(["git", "-C", proj, "worktree", "add",
                            "-q", wt, "-b", "feature"],
                           check=True, env=env)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(wt, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("<title id=\"poster-title\">main-proj ", fh.read())

    def test_bare_unborn_head_hint_is_not_checkout(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "src")
            os.mkdir(src)
            env = self.make_repo(src, commits=1)
            bare = os.path.join(td, "bare.git")
            subprocess.run(["git", "clone", "-q", "--bare", src,
                            bare], check=True, env=env)
            subprocess.run(["git", "-C", bare, "symbolic-ref",
                            "HEAD", "refs/heads/nope"],
                           check=True, env=env)
            proc = self.run_cli(bare)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("bare repository", proc.stderr)
            self.assertIn("symbolic-ref", proc.stderr)
            self.assertNotIn("check out", proc.stderr)

    def test_evil_merge_lines_count_clean_merge_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")

            def git(*args, check=True):
                return subprocess.run(["git", "-C", td, *args],
                                      check=check, env=env,
                                      capture_output=True,
                                      text=True)
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            with open(os.path.join(td, "f"), "w") as fh:
                fh.write("a\nb\nc\n")
            git("add", ".")
            git("commit", "-qm", "base")
            git("checkout", "-qb", "side")
            with open(os.path.join(td, "f"), "w") as fh:
                fh.write("a\nside\nc\n")
            git("commit", "-qam", "side")
            git("checkout", "-q", "-")
            with open(os.path.join(td, "f"), "w") as fh:
                fh.write("a\nmain\nc\n")
            git("commit", "-qam", "main")
            git("merge", "side", check=False)
            with open(os.path.join(td, "f"), "w") as fh:
                fh.write("a\nresolved\nextra\nc\n")
            git("add", "f")
            git("commit", "-qm", "merge")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            # base +3, side +1/-1, main +1/-1, evil merge +2/-1
            self.assertIn("+7 / \u22123", svg)

    def test_deinitialized_submodule_is_not_parent_poster(self):
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "proj")
            os.mkdir(proj)
            env = self.make_repo(proj, commits=1)
            add = subprocess.run(
                ["git", "-c", "protocol.file.allow=always",
                 "-C", proj, "submodule", "add", "-q", proj,
                 "sub"], env=env, capture_output=True, text=True)
            if add.returncode != 0:
                self.skipTest("submodule add unavailable: "
                              + add.stderr.strip()[:200])
            subprocess.run(["git", "-C", proj, "commit", "-qm",
                            "add-sub"], check=True, env=env)
            subprocess.run(["git", "-C", proj, "submodule",
                            "deinit", "-q", "sub"], check=True,
                           env=env)
            proc = self.run_cli(os.path.join(proj, "sub"))
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("not initialized", proc.stderr)


class AuditRound2(unittest.TestCase):
    def run_cli(self, *args, cwd=None, env=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True, cwd=cwd, env=env)

    def test_clean_merge_counts_every_commit_once(self):
        # Regression: --cc --numstat swallowed the commit after
        # a merge and double-counted the merged branch.
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")

            def git(*args):
                subprocess.run(["git", "-C", td, *args],
                               check=True, env=env,
                               capture_output=True)
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            with open(os.path.join(td, "f"), "w") as fh:
                fh.write("base\n")
            git("add", ".")
            git("commit", "-qm", "base")
            git("checkout", "-qb", "side")
            with open(os.path.join(td, "s.txt"), "w") as fh:
                fh.write("side\n")
            git("add", ".")
            git("commit", "-qm", "side")
            git("checkout", "-q", "-")
            with open(os.path.join(td, "m.txt"), "w") as fh:
                fh.write("main\n")
            git("add", ".")
            git("commit", "-qm", "main")
            git("merge", "-q", "--no-edit", "side")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("(4 commits,", proc.stdout)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn("+3 / \u22120", svg)
            self.assertIn("s.txt (1)", svg)

    def test_same_name_different_email_are_two_authors(self):
        mk = lambda email: {
            "sha": "x", "author": "Sam", "email": email,
            "date": datetime.date(2025, 1, 6), "subject": "",
            "files": [], "renames": [], "added": 1,
            "deleted": 0, "binary": 0}
        stats = rf.compute_stats([mk("sam@a.example"),
                                  mk("SAM@a.example"),
                                  mk("sam@b.example")])
        self.assertEqual(stats["author_count"], 2)
        svg = rf.render_svg("t", stats)
        import re
        self.assertEqual(
            len(re.findall(r"Sam #\d", svg)), 2)

    def test_grapheme_truncation_never_splits_emoji(self):
        family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
        out = rf._truncate(family * 30, 34)
        self.assertTrue(out.endswith("\u2026"))
        body = out[:-1]
        self.assertEqual(body.count(family) * len(family),
                         len(body))
        skin = "\U0001f44d\U0001f3fd"
        out = rf._truncate(skin * 30, 21)
        self.assertEqual((len(out) - 1) % len(skin), 0)
        flag = "\U0001f1f9\U0001f1fc"
        out = rf._truncate(flag * 30, 21)
        self.assertEqual((len(out) - 1) % len(flag), 0)

    def test_special_output_refused_regular_and_stdout_ok(self):
        with tempfile.TemporaryDirectory() as td:
            if hasattr(os, "mkfifo"):
                fifo = os.path.join(td, "poster.fifo")
                os.mkfifo(fifo)
                proc = self.run_cli("--demo", "-o", fifo)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("not a regular file", proc.stderr)
            if os.path.exists("/dev/null"):
                proc = self.run_cli("--demo", "-o", "/dev/null")
                self.assertEqual(proc.returncode, 2)
            out = os.path.join(td, "poster.svg")
            with open(out, "w") as fh:
                fh.write("old")
            proc = self.run_cli("--demo", "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = self.run_cli("--demo", "-o", "-")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("<svg", proc.stdout)
            # Dash-leading values get the = form hint.
            proc = self.run_cli("--title", "-foo")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--title=VALUE", proc.stderr)
            proc = self.run_cli("--demo", "--title=-foo",
                                "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)


class AuditRound3(unittest.TestCase):
    def run_cli(self, *args, cwd=None, env=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True, cwd=cwd, env=env)

    def test_grafts_do_not_truncate_history(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            for i in range(3):
                with open(os.path.join(td, "f"), "w") as fh:
                    fh.write(f"{i}\n")
                subprocess.run(["git", "-C", td, "add", "."],
                               check=True, env=env)
                subprocess.run(["git", "-C", td, "commit", "-qm",
                                f"c{i}"], check=True, env=env)
            head = subprocess.run(
                ["git", "-C", td, "rev-parse", "HEAD"],
                capture_output=True, text=True,
                env=env).stdout.strip()
            info = os.path.join(td, ".git", "info")
            os.makedirs(info, exist_ok=True)
            with open(os.path.join(info, "grafts"), "w") as fh:
                fh.write(head + "\n")
            proc = self.run_cli(td, "-o",
                                os.path.join(td, "p.svg"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("(3 commits,", proc.stdout)

    def test_rename_swap_lineage(self):
        mk = lambda day, files, renames=(): {
            "sha": "x", "author": "Ada", "email": "",
            "date": datetime.date.fromisoformat(day),
            "subject": "", "files": files,
            "renames": list(renames), "added": 1, "deleted": 0,
            "binary": 0}
        # Newest first: post-swap a touched, swap a<->b, then
        # pre-swap b once and a five times.
        commits = [mk("2025-01-09", ["a"]),
                   mk("2025-01-08", ["a", "b"],
                      [("a", "b"), ("b", "a")]),
                   mk("2025-01-07", ["b"])]
        commits += [mk("2025-01-06", ["a"])] * 5
        stats = rf.compute_stats(commits)
        self.assertEqual(dict(stats["hotspots"]),
                         {"b": 6, "a": 3})

    def test_author_whitespace_and_invisible_variants_merge(self):
        mk = lambda author: {
            "sha": "x", "author": author,
            "email": "ada@example.com",
            "date": datetime.date(2025, 1, 6), "subject": "",
            "files": [], "renames": [], "added": 1,
            "deleted": 0, "binary": 0}
        stats = rf.compute_stats(
            [mk("Ada Lovelace"), mk("Ada  Lovelace"),
             mk("Ada\u00a0Lovelace"), mk("Ada\u034f Lovelace"),
             mk("\u200b")])
        self.assertEqual(stats["author_count"], 2)
        names = [label.split("\x00")[0]
                 for label, _ in stats["authors"]]
        self.assertIn("(unknown)", names)

    def test_hangul_jamo_cluster_width(self):
        syllable = "\u1100\u1161\u11a8"  # L + V + T
        self.assertEqual(rf._display_width(syllable), 2)
        out = rf._truncate(syllable * 30, 21)
        self.assertEqual((len(out) - 1) % len(syllable), 0)


class CrossDrive(unittest.TestCase):
    def test_relpath_value_error_is_not_a_traceback(self):
        # Windows: repo/output on different drives makes
        # os.path.relpath raise ValueError.
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(
                    rf.os.path, "relpath",
                    side_effect=ValueError("different drive")):
                rf._validate_repo(td)  # must not raise
                warnings = rf._check_output(
                    os.path.join(td, "p.svg"), td)
            self.assertEqual(warnings, [])


class AuditRound5(unittest.TestCase):
    """B-line P1s: rename-target reuse, fail-closed scope,
    note legibility; plus --year/--theme friend feedback."""

    def mk(self, day="2025-01-06", files=(), renames=(),
           added_files=(), deleted_files=(), copies=()):
        return {"sha": "x", "author": "Ada", "email": "",
                "date": datetime.date.fromisoformat(day),
                "subject": "", "files": list(files),
                "renames": list(renames), "copies": list(copies),
                "added_files": list(added_files),
                "deleted_files": list(deleted_files),
                "added": 1, "deleted": 0, "binary": 0}

    def run_cli(self, *args, cwd=None, env=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True, cwd=cwd, env=env)

    def make_repo(self, td):
        env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                   GIT_AUTHOR_EMAIL="ada@example.com",
                   GIT_COMMITTER_NAME="Ada",
                   GIT_COMMITTER_EMAIL="ada@example.com")
        subprocess.run(["git", "init", "-q", td], check=True,
                       env=env)
        return env

    def commit(self, td, env, name, content, msg):
        with open(os.path.join(td, name), "w") as fh:
            fh.write(content)
        subprocess.run(["git", "-C", td, "add", "-A"],
                       check=True, env=env)
        subprocess.run(["git", "-C", td, "commit", "-qm", msg],
                       check=True, env=env)

    def test_rename_target_reuse_is_two_lineages(self):
        # Chronology: x created, renamed x->b, b touched,
        # b deleted, unrelated b created and touched. The two
        # b generations must not merge into one hotspot.
        commits = [
            self.mk("2025-01-11", ["b"]),
            self.mk("2025-01-10", ["b"], added_files=["b"]),
            self.mk("2025-01-09", ["b"], deleted_files=["b"]),
            self.mk("2025-01-08", ["b"]),
            self.mk("2025-01-07", ["b"],
                    renames=[("x", "b")]),
            self.mk("2025-01-06", ["x"], added_files=["x"]),
        ]
        stats = rf.compute_stats(commits)
        self.assertEqual(stats["hotspot_count"], 2)
        counts = sorted(n for _label, n in stats["hotspots"])
        self.assertEqual(counts, [2, 4])
        labels = [label.split("\x00")[0]
                  for label, _n in stats["hotspots"]]
        self.assertEqual(labels, ["b", "b"])
        svg = rf.render_svg("t", stats)
        import re
        self.assertEqual(
            len(re.findall(r"b #\d \(", svg)), 2)

    def test_rename_away_then_target_reused_by_rename(self):
        # Chronology: a->b, b->d (b vacated), c->b. The c
        # lineage ending at b is not the a lineage now at d.
        commits = [
            self.mk("2025-01-09", ["b"],
                    renames=[("c", "b")]),
            self.mk("2025-01-08", ["c"], added_files=["c"]),
            self.mk("2025-01-07", ["d"],
                    renames=[("b", "d")]),
            self.mk("2025-01-06", ["b"],
                    renames=[("a", "b")]),
            self.mk("2025-01-05", ["a"], added_files=["a"]),
        ]
        # Newest-first order must be reverse chronology; the
        # list above is already newest first except c's
        # creation sits between the two b renames in time but
        # touches only c, so lineage resolution is unaffected.
        stats = rf.compute_stats(commits)
        by_label = {}
        for label, n in stats["hotspots"]:
            by_label.setdefault(label.split("\x00")[0],
                                []).append(n)
        self.assertEqual(sorted(by_label["b"]), [2])
        self.assertEqual(by_label["d"], [3])

    def test_copy_is_not_followed_as_rename(self):
        commits = [
            self.mk("2025-01-07", ["copy.txt"],
                    copies=[("orig.txt", "copy.txt")]),
            self.mk("2025-01-06", ["orig.txt"],
                    added_files=["orig.txt"]),
        ]
        stats = rf.compute_stats(commits)
        self.assertEqual(dict(stats["hotspots"]),
                         {"copy.txt": 1, "orig.txt": 1})

    def test_scope_queries_fail_closed(self):
        with mock.patch.object(rf, "_git_query",
                               return_value=("fail", None)):
            self.assertIsNone(rf.other_ref_commits("."))
            self.assertIsNone(rf.is_shallow("."))
            self.assertIsNone(rf.root_commit_count("."))
        with mock.patch.object(rf, "_git_query",
                               return_value=("huge", None)):
            self.assertIsNone(rf.other_ref_commits("."))

    def test_custom_ref_and_stash_at_head(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td)
            self.commit(td, env, "f.txt", "a\n", "one")
            subprocess.run(["git", "-C", td, "checkout", "-qb",
                            "side"], check=True, env=env)
            self.commit(td, env, "g.txt", "g\n", "side-only")
            side = subprocess.run(
                ["git", "-C", td, "rev-parse", "HEAD"],
                capture_output=True, text=True,
                env=env).stdout.strip()
            subprocess.run(["git", "-C", td, "checkout", "-q",
                            "-"], check=True, env=env)
            subprocess.run(["git", "-C", td, "branch", "-qD",
                            "side"], check=True, env=env)
            # Only a custom ref keeps the side commit alive.
            subprocess.run(["git", "-C", td, "update-ref",
                            "refs/custom/foo", side],
                           check=True, env=env)
            subprocess.run(["git", "-C", td, "update-ref",
                            "refs/stash", "HEAD"],
                           check=True, env=env)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("other branches/tags/remotes",
                          proc.stderr)
            self.assertNotIn("a stash exists", proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("other refs/worktrees", fh.read())

    def test_note_footer_desc_and_aria(self):
        stats = rf.compute_stats(rf.demo_commits())
        note = ("HEAD history only — 12 commits on other "
                "refs/worktrees not included; uncommitted "
                "changes not included; stash not included; "
                "shallow clone — history truncated")
        svg = rf.render_svg("t", stats, note=note)
        ET.fromstring(svg)
        self.assertIn('aria-labelledby="poster-title '
                      'poster-desc"', svg)
        self.assertIn("Caveats: HEAD history only", svg)
        import re
        sizes = [int(n) for n in
                 re.findall(r'font-size="(\d+)"', svg)]
        self.assertGreaterEqual(min(sizes), 11)
        # Note is in the footer, not squeezed into subtitle.
        self.assertIn("history truncated", svg)

    def test_year_and_theme(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td)
            env24 = dict(env,
                         GIT_AUTHOR_DATE="2024-06-01T12:00:00Z",
                         GIT_COMMITTER_DATE="2024-06-01T12:00:00Z")
            self.commit(td, env24, "f.txt", "a\n", "old")
            env25 = dict(env,
                         GIT_AUTHOR_DATE="2025-06-01T12:00:00Z",
                         GIT_COMMITTER_DATE="2025-06-01T12:00:00Z")
            self.commit(td, env25, "f.txt", "b\n", "new")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "--year", "2025",
                                "--theme", "light", "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("(1 commit,", proc.stdout)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn("year 2025 only", svg)
            self.assertIn("#faf6ef", svg)
            proc = self.run_cli(td, "--year", "1999", "-o", out)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no commits", proc.stderr)

    def test_lfs_and_idempotent_output(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td)
            self.commit(td, env, ".gitattributes",
                        "*.bin filter=lfs diff=lfs merge=lfs "
                        "-text\n", "lfs")
            self.commit(td, env, "f.txt", "a\n", "one")
            out = os.path.join(td, "..",
                               os.path.basename(td) + "-p.svg")
            try:
                proc = self.run_cli(td, "-o", out)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("Git LFS", proc.stderr)
                with open(out, "rb") as fh:
                    first = fh.read()
                proc = self.run_cli(td, "-o", out)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(out, "rb") as fh:
                    self.assertEqual(fh.read(), first)
            finally:
                if os.path.exists(out):
                    os.unlink(out)

    def test_clamped_date_flagged(self):
        self.assertTrue(rf._date_was_clamped("10000-01-01"))
        self.assertFalse(rf._date_was_clamped("2025-01-06"))
        commits = rf.parse_log(
            record("a" * 40, "Ada", "10000-01-01",
                   ["1\t0\tf.txt"]))
        stats = rf.compute_stats(commits)
        self.assertEqual(stats["clamped_dates"], 1)

    def test_terminal_sanitize_strips_osc(self):
        dirty = "a\x1b]8;;https://example.com\x07link\x1b]8;;\x07b"
        clean = rf._sanitize_terminal(dirty)
        self.assertNotIn("\x1b", clean)
        self.assertNotIn("example.com", clean)


class AuditRound6(unittest.TestCase):
    def test_gitlink_file_transition_counts_lines(self):
        # gitlink -> file: the file side's lines count; a pure
        # pointer bump stays 0 lines.
        def raw(modes, path):
            return f":{modes} 0000000 1111111 T\x00{path}\x00"
        text = (
            SEP.join(["a" * 40, "Ada", "a@example.com",
                      "2025-01-07"]) + SEP
            + "\n" + raw("160000 100644", "sub")
            + "5\t0\tsub\x00" + SEP
            + SEP.join(["b" * 40, "Ada", "a@example.com",
                        "2025-01-06"]) + SEP
            + "\n" + raw("160000 160000", "sub")
            + "1\t1\tsub\x00" + SEP)
        commits = rf.parse_log(text)
        self.assertEqual(commits[0]["added"], 5)
        self.assertEqual(commits[1]["added"], 0)
        self.assertEqual(commits[1]["deleted"], 0)

    def test_diff_driver_pins_capped(self):
        many = "\n".join(f"diff.d{i}.binary true"
                         for i in range(5000))
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("ok", many, 0)):
            self.assertIsNone(rf._diff_driver_pins("."))
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("fail", None, 128)):
            self.assertIsNone(rf._diff_driver_pins("."))
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("fail", None, 1)):
            self.assertEqual(rf._diff_driver_pins("."), [])

    def test_run_capped_bounds_output(self):
        import sys as _sys
        rc, out, huge = rf._run_capped(
            [_sys.executable, "-c",
             "import sys; sys.stdout.write('x' * 1000000)"],
            4096, 30)
        self.assertTrue(huge)
        self.assertLessEqual(len(out), 4096)

    def test_segment_reader_long_paths_stay_distinct(self):
        import io
        import queue as queue_mod
        q = queue_mod.Queue()
        a = b"a" * 70000 + b"X\x00"
        b = b"a" * 70000 + b"Y\x00"
        rf._segment_reader(io.BytesIO(a + b), q)
        first, second = q.get(), q.get()
        self.assertNotEqual(first[0], second[0])
        self.assertIn("#", first[0])


class AuditRound7(unittest.TestCase):
    def test_pseudo_ref_unique_commit_warns(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            def commit(name, msg):
                with open(os.path.join(td, name), "w") as fh:
                    fh.write(msg + "\n")
                subprocess.run(["git", "-C", td, "add", "-A"],
                               check=True, env=env)
                subprocess.run(["git", "-C", td, "commit",
                                "-qm", msg], check=True, env=env)
            commit("f.txt", "one")
            subprocess.run(["git", "-C", td, "checkout", "-qb",
                            "side"], check=True, env=env)
            commit("g.txt", "side-only")
            side = subprocess.run(
                ["git", "-C", td, "rev-parse", "HEAD"],
                capture_output=True, text=True,
                env=env).stdout.strip()
            subprocess.run(["git", "-C", td, "checkout", "-q",
                            "-"], check=True, env=env)
            subprocess.run(["git", "-C", td, "branch", "-qD",
                            "side"], check=True, env=env)
            with open(os.path.join(td, ".git", "FETCH_HEAD"),
                      "w") as fh:
                fh.write(side + "\t\tbranch 'side'\n")
            out = os.path.join(td, "p.svg")
            proc = subprocess.run(
                [sys.executable,
                 os.path.join(os.path.dirname(__file__), "..",
                              "repofresco.py"),
                 td, "-o", out],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("not reachable from HEAD",
                          proc.stderr)
            self.assertIn("1 commit", proc.stderr)

    def test_demo_poster_says_synthetic(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "p.svg")
            proc = subprocess.run(
                [sys.executable,
                 os.path.join(os.path.dirname(__file__), "..",
                              "repofresco.py"),
                 "--demo", "-o", out],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("synthetic demo data", fh.read())


class AuditRound8(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True)

    def make_repo(self, td):
        env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                   GIT_AUTHOR_EMAIL="ada@example.com",
                   GIT_COMMITTER_NAME="Ada",
                   GIT_COMMITTER_EMAIL="ada@example.com")
        subprocess.run(["git", "init", "-q", td], check=True,
                       env=env)
        return env

    def commit(self, td, env, name, content, msg):
        path = os.path.join(td, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(content)
        subprocess.run(["git", "-C", td, "add", "-A"],
                       check=True, env=env)
        subprocess.run(["git", "-C", td, "commit", "-qm", msg],
                       check=True, env=env)

    def test_skip_worktree_seen_from_subdir_and_untracked_dir(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td)
            self.commit(td, env, "f.txt", "a\n", "one")
            self.commit(td, env, "sub/g.txt", "g\n", "two")
            subprocess.run(["git", "-C", td, "update-index",
                            "--skip-worktree", "f.txt"],
                           check=True, env=env)
            out = os.path.join(td, "posters", "p.svg")
            os.makedirs(os.path.dirname(out))
            with open(os.path.join(td, "posters", "hidden.txt"),
                      "w") as fh:
                fh.write("dirty\n")
            proc = self.run_cli(os.path.join(td, "sub"),
                                "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("skip-worktree", proc.stderr)
            self.assertIn("uncommitted changes", proc.stderr)

    def test_historical_lfs_and_corrupt_stash(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.make_repo(td)
            self.commit(td, env, ".gitattributes",
                        "*.bin filter=lfs -text\n", "lfs")
            self.commit(td, env, ".gitattributes",
                        "*.bin binary\n", "no-lfs")
            with open(os.path.join(td, ".git", "refs", "stash"),
                      "w") as fh:
                fh.write("garbage\n")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Git LFS", proc.stderr)
            self.assertIn("could not verify whether a stash",
                          proc.stderr)


class AuditRound9(unittest.TestCase):
    def test_filter_drivers_pinned_for_status(self):
        listing = ("filter.evil.clean touch /tmp/pwned; cat\n"
                   "filter.evil.smudge touch /tmp/pwned; cat\n")
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("ok", listing, 0)):
            pins = rf._filter_driver_pins(".")
        self.assertEqual(pins, ["filter.evil.clean=cat",
                                "filter.evil.smudge=cat"])
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("ok",
                              "filter.a=b.clean x\n", 0)):
            self.assertIsNone(rf._filter_driver_pins("."))

    def test_status_query_keeps_leading_space_column(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write("a\n")
            subprocess.run(["git", "-C", td, "add", "-A"],
                           check=True, env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm",
                            "one"], check=True, env=env)
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write("b\n")
            state, out = rf._status_query(td)
            self.assertEqual(state, "ok")
            self.assertTrue(out.startswith(" M f.txt"), out)


class AuditRound10(unittest.TestCase):
    def test_clean_repo_has_no_caveat(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            with open(os.path.join(td, "f.txt"), "w") as fh:
                fh.write("a\n")
            subprocess.run(["git", "-C", td, "add", "-A"],
                           check=True, env=env)
            subprocess.run(["git", "-C", td, "commit", "-qm",
                            "one"], check=True, env=env)
            out = os.path.join(td, "..",
                               os.path.basename(td) + "-p.svg")
            try:
                proc = subprocess.run(
                    [sys.executable,
                     os.path.join(os.path.dirname(__file__),
                                  "..", "repofresco.py"),
                     td, "-o", out],
                    capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr, "")
                with open(out, encoding="utf-8") as fh:
                    self.assertNotIn("Caveats:", fh.read())
            finally:
                if os.path.exists(out):
                    os.unlink(out)

    def test_long_timestamp_clamps_consistently(self):
        self.assertEqual(str(rf._parse_date("9" * 19)),
                         "9999-12-31")
        self.assertEqual(str(rf._parse_date("0000000000000000001")),
                         "1970-01-01")


class AuditRound11(unittest.TestCase):
    """Round-11 A/B/C tickets: ignored mailmap, core.bare,
    other-worktree/submodule output, evil gitlink/newline,
    DAG rename/rename, deinit submodule, -diff label."""

    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True, cwd=cwd)

    def env(self):
        return dict(os.environ, GIT_AUTHOR_NAME="Ada",
                    GIT_AUTHOR_EMAIL="ada@example.com",
                    GIT_COMMITTER_NAME="Ada",
                    GIT_COMMITTER_EMAIL="ada@example.com")

    def git(self, td, env, *args):
        subprocess.run(["git", "-C", td, *args], check=True,
                       env=env, capture_output=True, text=True)

    def make_repo(self, td, env=None):
        env = env or self.env()
        subprocess.run(["git", "init", "-q", "-b", "main", td],
                       check=True, env=env)
        return env

    def commit(self, td, env, name, content, msg):
        path = os.path.join(td, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        self.git(td, env, "add", "-A")
        self.git(td, env, "commit", "-qm", msg)

    def test_dag_rename_rename_nul_author_and_caps(self):
        def mk(files, renames=()):
            return {"sha": "x", "author": "Ada", "email": "",
                    "date": datetime.date(2025, 1, 6),
                    "subject": "", "files": list(files),
                    "renames": list(renames), "added": 1,
                    "deleted": 0}
        # a->b on one branch, a->c on the other, merge keeps
        # b: ancestor touches belong to b, either walk order.
        for order in (
                [mk(["b.txt"], [("a.txt", "b.txt")]),
                 mk(["c.txt"], [("a.txt", "c.txt")]),
                 mk(["a.txt"])],
                [mk(["c.txt"], [("a.txt", "c.txt")]),
                 mk(["b.txt"], [("a.txt", "b.txt")]),
                 mk(["a.txt"])]):
            stats = rf.compute_stats(
                order, head_paths=frozenset({"b.txt"}))
            self.assertEqual(dict(stats["hotspots"]),
                             {"b.txt": 2, "c.txt": 1})
        # NUL in a crafted author name must not drop/shift.
        text = SEP.join(["a" * 40, "Ad\x00a", "ada@x",
                         "1735689600", "\n1\t0\tf.txt", ""]) + SEP
        commits = rf.parse_log(text)
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["files"], ["f.txt"])
        # Aux lists share a byte budget, not just a count cap.
        entries = []
        for i in range(300):
            path = f"dir{i}/" + "x" * 40000
            entries.append(
                f":000000 100644 0000000 1111111 A{SEP}{path}{SEP}")
        text = (SEP.join(["b" * 40, "Ada", "ada@x",
                          "1735689600"]) + SEP + "\n"
                + "".join(entries) + SEP)
        commit = rf.parse_log(text)[0]
        self.assertTrue(commit["files_truncated"])
        self.assertLessEqual(
            sum(len(p) for p in commit["added_files"]),
            8 * 1024 * 1024)

    def test_desc_zalgo_and_shlex_quote(self):
        stats = rf.compute_stats(rf.demo_commits())
        svg = rf.render_svg("t", stats,
                            note="x" * 5000 + "ENDMARKER")
        self.assertIn("ENDMARKER", svg.split("</desc>")[0])
        self.assertLessEqual(len(rf._clean("a" + "\u0301" * 1000)),
                             5)
        exc = rf._classify_log_failure(
            "/tmp/a b;rm", "fatal: unable to read 0123\n")
        self.assertIn("'/tmp/a b;rm'", str(exc))

    def test_ignored_mailmap_attrs_and_core_bare(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            env = self.make_repo(repo)
            self.commit(repo, env, "f.txt", "a\n", "one")
            self.commit(repo, env, ".gitignore",
                        ".mailmap\n.gitattributes\n", "ignore")
            with open(os.path.join(repo, ".mailmap"), "w") as fh:
                fh.write("Renamed <ada@example.com> "
                         "Ada <ada@example.com>\n")
            with open(os.path.join(repo, ".gitattributes"),
                      "w") as fh:
                fh.write("f.txt binary\n")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertNotIn("Renamed", svg)
            self.assertIn("ignored .gitattributes", proc.stderr)
            # Must-stay-clean: ignored mailmap alone is inert.
            os.unlink(os.path.join(repo, ".gitattributes"))
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            # core.bare=true must not hide dirty work.
            with open(os.path.join(repo, "f.txt"), "w") as fh:
                fh.write("dirty\n")
            self.git(repo, env, "config", "core.bare", "true")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("uncommitted changes", proc.stderr)
            self.assertIn("core.bare", proc.stderr)

    def test_output_other_worktree_submodule_slash_git(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            sub = os.path.join(td, "subsrc")
            self.make_repo(sub, env)
            self.commit(sub, env, "s.txt", "s\n", "sub")
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "one")
            self.git(repo, env, "-c", "protocol.file.allow=always",
                     "submodule", "add", "-q", sub, "sub")
            self.git(repo, env, "commit", "-qm", "addsub")
            wt = os.path.join(td, "wt")
            self.git(repo, env, "worktree", "add", "-q", wt)
            # Tracked in another worktree / in a submodule.
            for target in (os.path.join(wt, "f.txt"),
                           os.path.join(repo, "sub", "s.txt")):
                proc = self.run_cli(repo, "-o", target)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("tracked by git", proc.stderr)
            # Trailing slash refuses instead of overwriting.
            poster = os.path.join(td, "poster.svg")
            with open(poster, "w") as fh:
                fh.write("old")
            proc = self.run_cli(repo, "-o", poster + "/")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("ends with a slash", proc.stderr)
            with open(poster) as fh:
                self.assertEqual(fh.read(), "old")
            # .GIT is the pointer on case-insensitive systems;
            # on case-sensitive ones it is an ordinary file.
            proc = self.run_cli(
                repo, "-o", os.path.join(repo, ".GIT"))
            if os.name == "nt" or \
                    sys.platform.startswith("darwin"):
                self.assertEqual(proc.returncode, 2)
                self.assertIn(".git pointer", proc.stderr)
            else:
                self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = self.run_cli(
                repo, "-o", os.path.join(repo, ".git"))
            self.assertEqual(proc.returncode, 2)
            # Ordinary .git file and dangling symlink are fine.
            ordinary = os.path.join(td, "plain", ".git")
            os.makedirs(os.path.dirname(ordinary))
            proc = self.run_cli("--demo", "-o", ordinary)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            target = os.path.join(td, "target.svg")
            link = os.path.join(td, "link.svg")
            try:
                os.symlink(target, link)
            except OSError:
                self.skipTest("symlinks unavailable")
            proc = self.run_cli("--demo", "-o", link)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.isfile(target))

    def test_deinit_submodule_tab_and_empty_git(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            sub = os.path.join(td, "subsrc")
            self.make_repo(sub, env)
            self.commit(sub, env, "s.txt", "s\n", "sub")
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "one")
            self.git(repo, env, "-c", "protocol.file.allow=always",
                     "submodule", "add", "-q", sub, "sub")
            names = ["sub"]
            if os.name != "nt":
                self.git(repo, env, "-c",
                         "protocol.file.allow=always",
                         "submodule", "add", "-q", sub,
                         "sub\tname")
                names.append("sub\tname")
            self.git(repo, env, "commit", "-qm", "addsubs")
            out = os.path.join(td, "p.svg")
            # Must-stay-clean: initialized submodule paints.
            proc = self.run_cli(os.path.join(repo, "sub"),
                                "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for name in names:
                self.git(repo, env, "submodule", "deinit", "-q",
                         "-f", "--", name)
                proc = self.run_cli(os.path.join(repo, name),
                                    "-o", out)
                self.assertEqual(proc.returncode, 2, name)
                self.assertIn("not initialized", proc.stderr)
            # Empty .git inside a deinit submodule still refuses.
            os.makedirs(os.path.join(repo, "sub", ".git"),
                        exist_ok=True)
            proc = self.run_cli(os.path.join(repo, "sub"),
                                "-o", out)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("not initialized", proc.stderr)

    def test_evil_gitlink_newline_and_clamped_year(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            sub = os.path.join(td, "subsrc")
            self.make_repo(sub, env)
            self.commit(sub, env, "s.txt", "s\n", "s1")
            self.commit(sub, env, "s.txt", "s\ns2\n", "s2")
            s2 = subprocess.run(
                ["git", "-C", sub, "rev-parse", "HEAD"],
                check=True, capture_output=True,
                text=True).stdout.strip()
            self.commit(sub, env, "s.txt", "s\ns2\ns3\n", "s3")
            s3 = subprocess.run(
                ["git", "-C", sub, "rev-parse", "HEAD"],
                check=True, capture_output=True,
                text=True).stdout.strip()
            self.git(sub, env, "checkout", "-q", "HEAD~2")
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "base")
            if os.name != "nt":
                self.commit(repo, env, "nl\nname.txt", "x\n",
                            "nl")
            self.git(repo, env, "-c", "protocol.file.allow=always",
                     "submodule", "add", "-q", sub, "sub")
            self.git(repo, env, "commit", "-qm", "addsub")
            self.git(repo, env, "checkout", "-qb", "side")
            self.git(os.path.join(repo, "sub"), env,
                     "checkout", "-q", s2)
            self.commit(repo, env, "g.txt", "g\n", "side")
            self.git(repo, env, "checkout", "-q", "main")
            self.commit(repo, env, "h.txt", "h\n", "main2")
            self.git(repo, env, "merge", "-q", "--no-commit",
                     "side")
            self.git(os.path.join(repo, "sub"), env,
                     "checkout", "-q", s3)
            with open(os.path.join(repo, "f.txt"), "a") as fh:
                fh.write("evil\n")
            if os.name != "nt":
                with open(os.path.join(repo, "nl\nname.txt"),
                          "a") as fh:
                    fh.write("evil2\n")
            self.git(repo, env, "add", "-A")
            merge_env = dict(
                env, GIT_AUTHOR_DATE="@999999999999 +0000",
                GIT_COMMITTER_DATE="@999999999999 +0000")
            self.git(repo, merge_env, "commit", "-qm", "evil")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            # Gitlink evil bump is 0 lines; newline file's
            # evil line counts and its hotspot survives.
            if os.name != "nt":
                self.assertIn("nl name.txt", svg)
            self.assertIn("−0", svg)
            # Clamped evil extras must not leak into 9999.
            proc = self.run_cli(repo, "--year", "9999",
                                "-o", out)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no commits", proc.stderr)

    def test_diff_disabled_label_and_binary_clean(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, ".gitattributes",
                        "*.txt -diff\n", "attrs")
            self.commit(repo, env, "f.txt", "a\nb\n", "text")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("-diff", proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("binary or -diff", fh.read())
            repo2 = os.path.join(td, "repo2")
            self.make_repo(repo2, env)
            with open(os.path.join(repo2, "b.bin"), "wb") as fh:
                fh.write(b"\x00\x01\x02")
            self.git(repo2, env, "add", "-A")
            self.git(repo2, env, "commit", "-qm", "bin")
            proc = self.run_cli(repo2, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("binary file", proc.stderr)
            self.assertNotIn("-diff", proc.stderr)

    def test_demo_gif_and_social_preview_guards(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "examples", "demo.gif"),
                  "rb") as fh:
            gif = fh.read()
        self.assertTrue(gif.startswith(b"GIF89a"))
        self.assertEqual(
            (int.from_bytes(gif[6:8], "little"),
             int.from_bytes(gif[8:10], "little")), (640, 336))
        self.assertTrue(gif.endswith(b"\x3b"))
        self.assertGreater(len(gif), 10000)
        # Count image descriptors by walking GIF blocks, and
        # keep the count in sync with the regeneration script.
        frames, i = 0, 13
        if gif[10] & 0x80:
            i += 3 * (2 ** ((gif[10] & 0x07) + 1))
        while i < len(gif) and gif[i] != 0x3B:
            if gif[i] == 0x21:  # extension: label + sub-blocks
                i += 2
                while gif[i]:
                    i += 1 + gif[i]
                i += 1
            elif gif[i] == 0x2C:  # image descriptor
                frames += 1
                packed = gif[i + 9]
                i += 10
                if packed & 0x80:
                    i += 3 * (2 ** ((packed & 0x07) + 1))
                i += 1  # LZW minimum code size
                while gif[i]:
                    i += 1 + gif[i]
                i += 1
            else:
                self.fail(f"bad GIF block {gif[i]:#x} at {i}")
        self.assertEqual(frames, 25)
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "make_demo_gif",
            os.path.join(root, "examples", "make_demo_gif.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.FRAME_COUNT, frames)
        self.assertEqual(len(module.frame_alphas()), frames)
        with open(os.path.join(root, "examples",
                               "social-preview.png"),
                  "rb") as fh:
            png = fh.read()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(
            (int.from_bytes(png[16:20], "big"),
             int.from_bytes(png[20:24], "big")), (1280, 640))
        self.assertTrue(os.path.isfile(
            os.path.join(root, "examples", "make_demo_gif.py")))

    def test_submodule_skip_output_and_driver_names(self):
        # Driver names like c++ must pin, not fail closed.
        listing = "filter.c++.clean evil\nfilter.c++.smudge evil\n"
        with mock.patch.object(
                rf, "_git_query_rc",
                return_value=("ok", listing, 0)):
            self.assertEqual(
                rf._filter_driver_pins("."),
                ["filter.c++.clean=cat",
                 "filter.c++.smudge=cat"])
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            sub = os.path.join(td, "subsrc")
            self.make_repo(sub, env)
            self.commit(sub, env, "s.txt", "s\n", "sub")
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "one")
            self.git(repo, env, "-c", "protocol.file.allow=always",
                     "submodule", "add", "-q", sub, "sub")
            self.git(repo, env, "commit", "-qm", "addsub")
            out = os.path.join(td, "p.svg")
            # Existing untracked output inside the submodule
            # is not uncommitted work on rerun.
            sub_out = os.path.join(repo, "sub", "poster.svg")
            proc = self.run_cli(repo, "-o", sub_out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = self.run_cli(repo, "-o", sub_out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("uncommitted changes", proc.stderr)
            os.unlink(sub_out)
            # Skip-worktree in a submodule is its own caveat,
            # not "uncommitted changes".
            self.git(os.path.join(repo, "sub"), env,
                     "update-index", "--skip-worktree", "s.txt")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("skip-worktree", proc.stderr)
            self.assertNotIn("uncommitted changes are not",
                             proc.stderr)

    def test_shallow_merge_roots_and_fake_git_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "base")
            self.git(repo, env, "checkout", "-qb", "side")
            self.commit(repo, env, "g.txt", "g\n", "side")
            self.git(repo, env, "checkout", "-q", "main")
            self.commit(repo, env, "h.txt", "h\n", "main2")
            self.git(repo, env, "merge", "-q", "-m", "merge",
                     "side")
            shallow = os.path.join(td, "shallow")
            subprocess.run(
                ["git", "clone", "-q", "--depth", "1",
                 "file://" + repo, shallow],
                check=True, env=env)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(shallow, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("shallow", proc.stderr)
            self.assertNotIn("root commits", proc.stderr)
            # Tracked fake-git fixture: output inside it is
            # allowed (tracked-file warning still applies).
            fixture = os.path.join(repo, "fixture")
            os.makedirs(os.path.join(fixture, "objects"))
            os.makedirs(os.path.join(fixture, "refs"))
            for name in ("HEAD", "config", "poster.svg"):
                with open(os.path.join(fixture, name), "w") as fh:
                    fh.write("fixture\n")
            self.git(repo, env, "add", "-A")
            self.git(repo, env, "commit", "-qm", "fixture")
            proc = self.run_cli(
                repo, "-o", os.path.join(fixture, "poster.svg"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("tracked by git", proc.stderr)

    def test_clean_filter_crlf_sparse_lfs_notes_info(self):
        # LFS overridden later for the same pattern is off.
        self.assertFalse(rf._attrs_use_lfs(
            "*.bin filter=lfs\n*.bin -filter\n"))
        self.assertTrue(rf._attrs_use_lfs("*.bin filter=lfs\n"))
        self.assertFalse(rf._attrs_diff_disabled(
            "*.txt -diff\n*.txt diff\n"))
        self.assertTrue(rf._attrs_diff_disabled(
            "*.txt -diff\n"))
        # Trailing comments are invalid attribute names; git
        # ignores the whole line, and so does the label.
        self.assertFalse(rf._attrs_diff_disabled(
            "*.txt text # -diff\n"))
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, ".gitattributes",
                        "*.txt text\n", "attrs")
            self.commit(repo, env, "f.txt", "a\n", "one")
            # CRLF worktree copy of the LF attrs blob is clean.
            with open(os.path.join(repo, ".gitattributes"),
                      "wb") as fh:
                fh.write(b"*.txt text\r\n")
            # Comment-only info files and an empty notes ref
            # are harmless; a comment-only excludesFile too.
            git_dir = os.path.join(repo, ".git")
            with open(os.path.join(git_dir, "info",
                                   "attributes"), "w") as fh:
                fh.write("# nothing here\n")
            empty_tree = subprocess.run(
                ["git", "-C", repo, "mktree"],
                input="", check=True, capture_output=True,
                text=True, env=env).stdout.strip()
            note_commit = subprocess.run(
                ["git", "-C", repo, "commit-tree", empty_tree,
                 "-m", "empty notes"],
                check=True, capture_output=True, text=True,
                env=env).stdout.strip()
            self.git(repo, env, "update-ref",
                     "refs/notes/commits", note_commit)
            excludes = os.path.join(td, "excludes")
            with open(excludes, "w") as fh:
                fh.write("# empty\n")
            self.git(repo, env, "config", "core.excludesFile",
                     excludes)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("git notes", proc.stderr)
            self.assertNotIn("info/attributes", proc.stderr)
            self.assertNotIn("excludesfile", proc.stderr)
            self.assertNotIn(".gitattributes may", proc.stderr)

    def test_output_nested_repo_and_worktree_pseudo_ref(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "one")
            inner = os.path.join(repo, "inner")
            self.make_repo(inner, env)
            self.commit(inner, env, "poster.svg", "old\n",
                        "inner")
            proc = self.run_cli(
                repo, "-o", os.path.join(inner, "poster.svg"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("tracked by git", proc.stderr)
            self.assertIn("uncommitted changes", proc.stderr)
            # Linked worktree MERGE_HEAD holding an otherwise
            # unreachable commit is labelled from main.
            self.git(repo, env, "checkout", "-qb", "side")
            self.commit(repo, env, "g.txt", "g\n", "side")
            side = subprocess.run(
                ["git", "-C", repo, "rev-parse", "HEAD"],
                check=True, capture_output=True,
                text=True).stdout.strip()
            self.git(repo, env, "checkout", "-q", "main")
            wt = os.path.join(td, "wt")
            self.git(repo, env, "worktree", "add", "-q", wt)
            self.git(repo, env, "branch", "-q", "-D", "side")
            wt_git = os.path.join(repo, ".git", "worktrees",
                                  "wt")
            with open(os.path.join(wt_git, "MERGE_HEAD"),
                      "w") as fh:
                fh.write(side + "\n")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("other branches", proc.stderr)

    def test_fifo_preflight_mailmap_symlink_and_case(self):
        # Same email, case variants of one name: one author.
        def mk(author):
            return {"sha": "x", "author": author,
                    "email": "ada@example.com",
                    "date": datetime.date(2025, 1, 6),
                    "subject": "", "files": [], "added": 0,
                    "deleted": 0}
        stats = rf.compute_stats([mk("Ada"), mk("ADA")])
        self.assertEqual(stats["author_count"], 1)
        self.assertIn("Ada", stats["authors"][0][0])
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, "f.txt", "a\n", "one")
            if os.name != "nt":
                self.commit(
                    repo, env, "docs/mailmap",
                    "Renamed <ada@example.com> "
                    "Ada <ada@example.com>\n", "mailmap")
                os.symlink("docs/mailmap",
                           os.path.join(repo, ".mailmap"))
                self.git(repo, env, "add", "-A")
                self.git(repo, env, "commit", "-qm", "link")
                out = os.path.join(td, "p.svg")
                proc = self.run_cli(repo, "-o", out)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(out, encoding="utf-8") as fh:
                    self.assertIn("Renamed", fh.read())
                self.git(repo, env, "config", "core.symlinks",
                         "false")
                proc = self.run_cli(repo, "-o", out)
                self.assertIn("core.symlinks", proc.stderr)
                # FIFO .git/index refuses fast, never hangs.
                index = os.path.join(repo, ".git", "index")
                os.unlink(index)
                os.mkfifo(index)
                proc = subprocess.run(
                    [sys.executable,
                     os.path.join(os.path.dirname(__file__),
                                  "..", "repofresco.py"),
                     repo, "-o", out],
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("not a regular file", proc.stderr)

    def test_configured_lfs_warns_inert_info_files_do_not(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            self.commit(repo, env, ".gitattributes",
                        "*.bin filter=lfs diff=lfs merge=lfs "
                        "-text\n", "attrs")
            self.commit(repo, env, "f.txt", "a\n", "one")
            info = os.path.join(repo, ".git", "info")
            with open(os.path.join(info, "attributes"),
                      "w") as fh:
                fh.write("*.txt linguist-generated "
                         "export-ignore\n")
            with open(os.path.join(info, "exclude"),
                      "w") as fh:
                fh.write("*.swp\n.DS_Store\n")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(repo, "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            # Configured LFS warns even before any *.bin or
            # pointer exists; inert info files stay silent.
            self.assertIn("Git LFS", proc.stderr)
            self.assertNotIn("info/attributes", proc.stderr)
            self.assertNotIn("info/exclude", proc.stderr)
            # Must-flag: patterns that actually bite.
            with open(os.path.join(repo, "x.swp"), "w") as fh:
                fh.write("swap")
            with open(os.path.join(info, "attributes"),
                      "a") as fh:
                fh.write("*.txt binary\n")
            proc = self.run_cli(repo, "-o", out)
            self.assertIn("info/exclude", proc.stderr)
            self.assertIn("info/attributes", proc.stderr)

    def test_diff_relative_and_fifo_attrs_and_bool_config(self):
        with tempfile.TemporaryDirectory() as td:
            env = self.env()
            repo = os.path.join(td, "repo")
            self.make_repo(repo, env)
            os.makedirs(os.path.join(repo, "sub"))
            self.commit(repo, env, "sub/a.txt", "a\n", "one")
            self.commit(repo, env, "top.txt", "t\n", "two")
            with open(os.path.join(repo, ".git", "config"),
                      "a") as fh:
                fh.write("[diff]\n\trelative = true\n")
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(os.path.join(repo, "sub"),
                                "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("top.txt", fh.read())
            # core.autocrlf labelling is covered by code
            # review; the sandbox git wrapper strips that
            # key from config reads, so it cannot be
            # fixture-tested here (CI runs unwrapped).
            if os.name != "nt":
                # Ignored FIFO .gitattributes must not hang.
                self.commit(repo, env, ".gitignore",
                            "sub/.gitattributes\n", "ignore")
                os.mkfifo(os.path.join(
                    repo, "sub", ".gitattributes"))
                proc = subprocess.run(
                    [sys.executable,
                     os.path.join(os.path.dirname(__file__),
                                  "..", "repofresco.py"),
                     repo, "-o", out],
                    capture_output=True, text=True, timeout=30)
                self.assertIn(proc.returncode, (0, 2))
                self.assertTrue(
                    "not a regular file" in proc.stderr
                    or ".gitattributes" in proc.stderr)


class Wrapped(unittest.TestCase):
    """--wrapped: one calendar year, twelve monthly buckets."""

    def mk(self, day):
        return {"sha": "x", "author": "Ada", "email": "",
                "date": datetime.date.fromisoformat(day),
                "subject": "", "files": ["f.txt"], "renames": [],
                "added": 1, "deleted": 0, "binary": 0}

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable,
             os.path.join(os.path.dirname(__file__), "..",
                          "repofresco.py"), *args],
            capture_output=True, text=True)

    def test_monthly_buckets_and_render(self):
        commits = [self.mk("2025-06-15"), self.mk("2025-01-20"),
                   self.mk("2025-01-06")]
        stats = rf.compute_stats(commits, wrapped_year=2025)
        label, buckets = stats["rhythm"]
        self.assertEqual(label, "commits per month")
        self.assertEqual(len(buckets), 12)
        self.assertEqual(buckets[0],
                         (datetime.date(2025, 1, 1), 2))
        self.assertEqual(buckets[5],
                         (datetime.date(2025, 6, 1), 1))
        # Empty months stay visible, December included.
        self.assertEqual(buckets[11],
                         (datetime.date(2025, 12, 1), 0))
        svg = rf.render_svg("t", stats)
        ET.fromstring(svg)
        self.assertIn("2025 WRAPPED", svg)
        self.assertIn("2025 wrapped git history poster", svg)
        self.assertIn("busiest month Jan 2025 (2 commits)", svg)
        for month in ("Jan", "Jun", "Dec"):
            self.assertIn(f">{month}</text>", svg)
        # Must-stay-clean: the plain poster is unchanged in kind.
        plain = rf.render_svg(
            "t", rf.compute_stats(commits))
        self.assertNotIn("WRAPPED", plain)
        self.assertIn("commits per week", plain)
        with self.assertRaises(ValueError):
            rf.compute_stats(commits, wrapped_year=10000)

    def test_cli_wrapped_year_and_empty_year(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ada",
                       GIT_AUTHOR_EMAIL="ada@example.com",
                       GIT_COMMITTER_NAME="Ada",
                       GIT_COMMITTER_EMAIL="ada@example.com")
            subprocess.run(["git", "init", "-q", td], check=True,
                           env=env)
            for name, when in (("a.txt", "2024-06-01T12:00:00Z"),
                               ("b.txt", "2025-03-01T12:00:00Z"),
                               ("c.txt", "2025-03-02T12:00:00Z")):
                with open(os.path.join(td, name), "w") as fh:
                    fh.write("x\n")
                dated = dict(env, GIT_AUTHOR_DATE=when,
                             GIT_COMMITTER_DATE=when)
                subprocess.run(["git", "-C", td, "add", "-A"],
                               check=True, env=dated)
                subprocess.run(
                    ["git", "-C", td, "commit", "-qm", name],
                    check=True, env=dated)
            out = os.path.join(td, "p.svg")
            proc = self.run_cli(td, "--wrapped", "--year",
                                "2025", "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("(2 commits,", proc.stdout)
            with open(out, encoding="utf-8") as fh:
                svg = fh.read()
            self.assertIn("2025 WRAPPED", svg)
            self.assertIn("2025 wrapped (UTC author dates)", svg)
            self.assertIn("busiest month Mar 2025 (2 commits)",
                          svg)
            proc = self.run_cli(td, "--wrapped", "--year",
                                "1999", "-o", out)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no commits", proc.stderr)
            self.assertIn("--wrapped", proc.stderr)

    def test_demo_wrapped_default_year(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "p.svg")
            proc = self.run_cli("--demo", "--wrapped", "--year",
                                "2025", "-o", out)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, encoding="utf-8") as fh:
                self.assertIn("2025 WRAPPED", fh.read())
            # Without --year, --wrapped means the current UTC
            # year; demo data covers 2025 only.
            proc = self.run_cli("--demo", "--wrapped", "-o", out)
            current = datetime.datetime.now(
                datetime.timezone.utc).year
            if current == 2025:
                self.assertEqual(proc.returncode, 0, proc.stderr)
            else:
                self.assertEqual(proc.returncode, 2)
                self.assertIn("try --year 2025", proc.stderr)


class DocConsistency(unittest.TestCase):
    def test_docs_agree_on_rounds_pin_and_bump_guard(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        def read(rel):
            with open(os.path.join(root, rel),
                      encoding="utf-8") as fh:
                return fh.read()
        changelog = read("CHANGELOG.md")
        self.assertIn("twelve\naudit rounds", changelog)
        self.assertIn("**Round 12:**", changelog)
        self.assertNotIn("eleven", changelog)
        readme = read("README.md")
        # Pin lag is disclosed until it is repointed at a
        # CI-verified commit; the guard bounds the lag.
        self.assertIn("lags current `main`", readme)
        self.assertIn("python-executable", readme)
        release = read(os.path.join(
            ".github", "workflows", "release.yml"))
        self.assertIn("more than 5", release)
        self.assertIn("containing unreleased work", release)
        self.assertIn("Next release is", release)
        ledger = read(os.path.join(
            "docs", "release-ledger.md"))
        self.assertIn("pre-release prose", ledger)
        # Camo/img embeds do not fire SVG hover tooltips; the
        # README must not promise hovering in a README embed.
        self.assertIn("camo", readme)
        self.assertIn("opened directly", readme)
        self.assertNotIn("hovering a bar shows", readme)
        self.assertIn("--wrapped", readme)

    def test_action_yml_marketplace_ready(self):
        # docs/marketplace.md promises these stay true until
        # listing day: Marketplace caps the description at
        # 125 characters and branding icon/color come from
        # fixed allowed sets.
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "action.yml"),
                  encoding="utf-8") as fh:
            action = fh.read()
        desc = re.search(r"^description: (.+)$", action, re.M)
        self.assertIsNotNone(desc)
        self.assertLessEqual(len(desc.group(1)), 125)
        self.assertRegex(action, r"(?m)^name: .+")
        icon = re.search(r"(?m)^  icon: (\S+)$", action)
        color = re.search(r"(?m)^  color: (\S+)$", action)
        self.assertIn(icon.group(1), {
            "activity", "airplay", "alert-circle", "align-justify",
            "anchor", "aperture", "archive", "arrow-down-circle",
            "arrow-down-left", "arrow-down-right", "arrow-down",
            "arrow-left-circle", "arrow-left", "arrow-right-circle",
            "arrow-right", "arrow-up-circle", "arrow-up-left",
            "arrow-up-right", "arrow-up", "at-sign", "award", "bar-chart-2",
            "bar-chart", "battery-charging", "battery", "bell-off",
            "bell", "book-open", "book", "bookmark", "box", "briefcase",
            "calendar", "camera-off", "camera", "cast", "check-circle",
            "check-square", "check", "chevron-down", "chevron-left",
            "chevron-right", "chevron-up", "chevrons-down",
            "chevrons-left", "chevrons-right", "chevrons-up", "circle",
            "clipboard", "clock", "cloud-drizzle", "cloud-lightning",
            "cloud-off", "cloud-rain", "cloud-snow", "cloud",
            "code", "command", "compass", "copy", "corner-down-left",
            "corner-down-right", "corner-left-down", "corner-left-up",
            "corner-right-down", "corner-right-up", "corner-up-left",
            "corner-up-right", "cpu", "credit-card", "crop",
            "crosshair", "database", "delete", "disc", "dollar-sign",
            "download-cloud", "download", "droplet", "edit-2", "edit-3",
            "edit", "external-link", "eye-off", "eye", "facebook",
            "fast-forward", "feather", "file-minus", "file-plus",
            "file-text", "file", "film", "filter", "flag", "folder-minus",
            "folder-plus", "folder", "gift", "git-branch", "git-commit",
            "git-merge", "git-pull-request", "globe", "grid",
            "hard-drive", "hash", "headphones", "heart", "help-circle",
            "home", "image", "inbox", "info", "instagram", "layers",
            "layout", "life-buoy", "link-2", "link", "list", "loader",
            "lock", "log-in", "log-out", "mail", "map-pin", "map",
            "maximize-2", "maximize", "meh", "menu", "message-circle",
            "message-square", "mic-off", "mic", "minimize-2", "minimize",
            "minus-circle", "minus-square", "minus", "monitor", "moon",
            "more-horizontal", "more-vertical", "move", "music",
            "navigation-2", "navigation", "octagon", "package",
            "paperclip", "pause-circle", "pause", "percent", "phone-call",
            "phone-forwarded", "phone-incoming", "phone-missed",
            "phone-off", "phone-outgoing", "phone", "pie-chart",
            "play-circle", "play", "plus-circle", "plus-square", "plus",
            "pocket", "power", "printer", "radio", "refresh-ccw",
            "refresh-cw", "repeat", "rewind", "rotate-ccw", "rotate-cw",
            "rss", "save", "scissors", "search", "send", "server",
            "settings", "share-2", "share", "shield-off", "shield",
            "shopping-bag", "shopping-cart", "shuffle", "sidebar",
            "skip-back", "skip-forward", "slash", "sliders",
            "smartphone", "smile", "speaker", "square", "star",
            "stop-circle", "sun", "sunrise", "sunset", "tablet", "tag",
            "target", "terminal", "thermometer", "thumbs-down",
            "thumbs-up", "toggle-left", "toggle-right", "trash-2",
            "trash", "trending-down", "trending-up", "triangle",
            "truck", "tv", "twitch", "twitter", "type", "umbrella",
            "underline", "unlock", "upload-cloud", "upload", "user-check",
            "user-minus", "user-plus", "user-x", "user", "users",
            "video-off", "video", "voicemail", "volume-1", "volume-2",
            "volume-x", "volume", "watch", "wifi-off", "wifi", "wind",
            "x-circle", "x-octagon", "x-square", "x", "youtube",
            "zap-off", "zap", "zoom-in", "zoom-out"})
        self.assertIn(color.group(1), {
            "white", "yellow", "blue", "green", "orange", "red",
            "purple", "gray-dark"})
        with open(os.path.join(root, "docs", "marketplace.md"),
                  encoding="utf-8") as fh:
            listing = fh.read()
        self.assertIn("prepared, not listed", listing)
        self.assertIn(desc.group(1), " ".join(listing.split()))

    def test_labels_scorecard_and_self_poster_docs(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        def read(rel):
            with open(os.path.join(root, rel),
                      encoding="utf-8") as fh:
                return fh.read()
        labels = read(os.path.join(".github", "labels.yml"))
        names = re.findall(r"(?m)^- name: (.+)$", labels)
        self.assertEqual(len(names), 17)
        self.assertEqual(len(set(names)), 17)
        colors = re.findall(r'(?m)^  color: "?([0-9a-f]{6})"?$',
                            labels)
        self.assertEqual(len(colors), 17)
        scorecard = read(os.path.join(
            ".github", "workflows", "scorecard.yml"))
        self.assertRegex(
            scorecard, r"ossf/scorecard-action@[0-9a-f]{40}")
        self.assertIn("publish_results: true", scorecard)
        # Real dogfood poster exists and both READMEs label
        # synthetic vs real honestly, with alt text.
        self.assertTrue(os.path.isfile(
            os.path.join(root, "examples", "self.svg")))
        readme = read("README.md")
        self.assertIn("examples/self.svg", readme)
        self.assertIn("real dogfood output", readme)
        zh = read("README.zh-TW.md")
        self.assertIn("examples/demo.gif", zh)
        self.assertIn("examples/self.svg", zh)
        self.assertIn("合成範例資料", zh)
