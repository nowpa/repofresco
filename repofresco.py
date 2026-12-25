#!/usr/bin/env python3
"""RepoFresco — turn a local git history into a shareable SVG poster.

Zero dependencies (Python 3.9+ standard library + the `git` binary).
Reads commit metadata only; never touches the network and never
modifies the repository.

Usage:
    python3 repofresco.py [REPO] [-o poster.svg] [--title NAME]
    python3 repofresco.py --demo -o poster.svg   # synthetic sample data
"""

import argparse
import collections
import difflib
import datetime
import html
import os
import re
import signal
import subprocess
import sys
import unicodedata

__version__ = "0.1.1"


class RepoFrescoError(Exception):
    """User-facing failure (bad path, not a repo, empty history)."""


# NUL separates header fields and numstat entries (`git log -z`):
# author names, subjects, and filenames can all contain the usual
# control-character separators (\x1f/\x1e), tabs, and newlines, but
# none of them can contain NUL. The subject is not read at all —
# the poster never shows it, and reading it only added a way for a
# crafted subject to corrupt parsing.
_SEP = "\x00"


# ---------------------------------------------------------------- data

def _parse_date(text):
    """Author date as a `datetime.date`, clamped to the calendar
    Python can represent: a year-10000 (or year-0000) author date
    from an imported/crafted history must not silently drop the
    commit — or, if it is the only one, make the tool claim the
    repository has no commits."""
    m = re.match(r"(-?\d+)-(\d{1,2})-(\d{1,2})", text.strip())
    if not m:
        return None
    year = min(9999, max(1, int(m.group(1))))
    month = min(12, max(1, int(m.group(2))))
    day = min(31, max(1, int(m.group(3))))
    while True:
        try:
            return datetime.date(year, month, day)
        except ValueError:  # e.g. Feb 30 in a crafted history
            day -= 1


def parse_log(text):
    """Parse `git log -z --numstat` output in our NUL format.

    Per commit: sha, author, ISO date (NUL-separated), then numstat
    entries (added<TAB>deleted<TAB>path; binary files show '-'),
    each NUL-terminated, then an empty token. A rename/copy entry
    has an empty path and is followed by the old and new path as
    separate tokens — so a file literally named "a => b.txt" or
    "dir/{old => new}/f" is a hotspot under its real name, not
    mangled into "b.txt" / "dir/new/f" by rename guessing.
    Paths arrive raw (no C-quoting) under -z, so tab/newline/quote
    and non-ASCII names need no unquoting. Returns commit dicts,
    newest first (git's order)."""
    tokens = text.split(_SEP)
    commits = []
    i, n = 0, len(tokens)
    while i < n:
        sha = tokens[i].strip()
        i += 1
        if not sha:
            continue
        if i + 1 >= n:
            break
        author, date_s = tokens[i], tokens[i + 1]
        i += 2
        date = _parse_date(date_s)
        files, added, deleted = [], 0, 0
        first_entry = True
        while i < n and tokens[i] != "":
            entry = tokens[i]
            i += 1
            if first_entry and entry.startswith("\n"):
                entry = entry[1:]
            first_entry = False
            parts = entry.split("\t", 2)
            if len(parts) < 3:
                continue
            a, d, path = parts
            if not path:  # rename/copy: old and new follow as tokens
                if i + 1 >= n:
                    break
                path = tokens[i + 1]
                i += 2
            if a.isdigit():
                added += int(a)
            if d.isdigit():
                deleted += int(d)
            if path:
                files.append(path)
        i += 1  # skip the empty commit-separator token
        if date is None:
            continue
        commits.append({
            "sha": sha,
            "author": author.strip() or "(unknown)",
            "date": date,
            "subject": "",
            "files": files,
            "added": added,
            "deleted": deleted,
        })
    return commits


def _git_ok(repo, *args):
    """Run a read-only git query; return stripped stdout or None."""
    try:
        proc = subprocess.run(["git", "-C", repo, *args],
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def is_shallow(repo):
    """True for a shallow clone, whose poster would otherwise present
    truncated history as the whole story."""
    return _git_ok(repo, "rev-parse", "--is-shallow-repository") == "true"


def read_history(repo):
    """Return commits for the repo at `repo`, or raise RepoFrescoError."""
    if not os.path.exists(repo):
        raise RepoFrescoError(
            f"no such directory: {repo} (check the path; omit REPO "
            f"to use the current directory)")
    if not os.path.isdir(repo):
        raise RepoFrescoError(
            f"not a directory: {repo} is a file — pass the "
            f"repository directory that contains it")
    # %aN (not %an): respect .mailmap, so a renamed author is not
    # counted as two people on their own poster.
    fmt = "%x00".join(["%H", "%aN", "%ad"]) + "%x00"
    # -z: numstat paths arrive raw and NUL-terminated (renames as
    # separate old/new tokens), so no C-quoting to undo and no
    # rename guessing. core.quotepath=false is belt-and-braces for
    # any path git still chooses to quote.
    cmd = ["git", "-c", "core.quotepath=false", "-C", repo, "log",
           "--numstat", "-z",
           "--date=short", f"--pretty=format:{fmt}"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=120)
    except FileNotFoundError:
        raise RepoFrescoError("`git` binary not found on PATH")
    except subprocess.TimeoutExpired:
        raise RepoFrescoError("git log timed out (very large history?)")
    if proc.returncode != 0:
        err = proc.stderr.strip().splitlines()
        detail = err[0] if err else "git log failed"
        if "dubious ownership" in proc.stderr:
            # git refuses repos owned by another user (shared drive,
            # extracted archive); "not a git repository" would send
            # the user debugging the wrong thing.
            raise RepoFrescoError(
                f"git refuses this repository (dubious ownership): "
                f"{repo} — if you trust it, run: git config --global "
                f"--add safe.directory {os.path.abspath(repo)}")
        if "does not have any commits" in proc.stderr or \
           "unknown revision" in proc.stderr or \
           "bad default revision" in proc.stderr:
            # HEAD may be unborn (fresh orphan branch) while other
            # branches hold the real history — say so instead of
            # claiming the repository is empty.
            if _git_ok(repo, "for-each-ref", "--count=1",
                       "refs/heads/"):
                raise RepoFrescoError(
                    f"HEAD has no commits (unborn/orphan branch?) in "
                    f"{repo}, but other branches do — check out a "
                    f"branch with history and retry")
            raise RepoFrescoError(f"repository has no commits yet: {repo}")
        raise RepoFrescoError(f"not a git repository: {repo} ({detail})")
    commits = parse_log(proc.stdout)
    if not commits:
        raise RepoFrescoError(f"repository has no commits yet: {repo}")
    return commits


def repo_title(repo):
    """Default poster title: the repository's own name, not wherever
    the user happened to stand. Running from a subdirectory, passing
    the .git directory, or pointing at a bare clone must not title
    the poster "src", ".git", or "myproj.git"."""
    given = os.path.abspath(repo)
    top = _git_ok(repo, "rev-parse", "--show-toplevel")
    if top:
        # An explicit path to the root keeps its own (possibly
        # symlinked) name; a subdirectory gets the root's name.
        if os.path.realpath(given) == os.path.realpath(top):
            return os.path.basename(given) or "repository"
        return os.path.basename(top) or "repository"
    git_dir = _git_ok(repo, "rev-parse", "--absolute-git-dir")
    if git_dir:
        name = os.path.basename(git_dir)
        if name == ".git":  # the .git dir itself was passed
            name = os.path.basename(os.path.dirname(git_dir))
        elif name.endswith(".git"):  # bare clone: myproj.git
            name = name[:-4]
        return name or "repository"
    return os.path.basename(given) or "repository"


def demo_commits():
    """Deterministic synthetic history so the poster can be previewed
    without a repository at hand."""
    authors = ["Ada", "Ben", "Chia", "Dev"]
    files = ["src/app.py", "src/util.py", "README.md", "tests/test_app.py",
             "src/api.py", "docs/guide.md", "src/db.py", "pyproject.toml"]
    start = datetime.date(2025, 1, 6)
    commits = []
    # Simple LCG: same poster on every machine, no random module state.
    seed = 42
    def rnd(n):
        nonlocal seed
        seed = (seed * 1103515245 + 12345) % (2 ** 31)
        return seed % n
    for week in range(40):
        for _ in range(1 + rnd(6) + (3 if 12 <= week <= 20 else 0)):
            day = start + datetime.timedelta(days=week * 7 + rnd(6))
            commits.append({
                "sha": f"{len(commits):040x}",
                "author": authors[rnd(len(authors))],
                "date": day,
                "subject": "demo commit",
                "files": [files[rnd(len(files))] for _ in range(1 + rnd(3))],
                "added": 5 + rnd(120),
                "deleted": rnd(60),
            })
    commits.sort(key=lambda c: c["date"], reverse=True)
    return commits


# --------------------------------------------------------------- stats

def compute_stats(commits):
    dates = [c["date"] for c in commits]
    per_day = collections.Counter(dates)
    busiest_day, busiest_count = max(per_day.items(),
                                     key=lambda kv: (kv[1], kv[0]))
    authors = collections.Counter(c["author"] for c in commits)
    hotspots = collections.Counter()
    for c in commits:
        hotspots.update(set(c["files"]))
    return {
        "total": len(commits),
        "authors": authors.most_common(),
        "hotspots": hotspots.most_common(),
        "first": min(dates),
        "last": max(dates),
        "active_days": len(per_day),
        "busiest_day": busiest_day,
        "busiest_count": busiest_count,
        "added": sum(c["added"] for c in commits),
        "deleted": sum(c["deleted"] for c in commits),
        "longest_streak": _longest_streak(sorted(per_day)),
        "rhythm": _rhythm(commits),
    }


def _longest_streak(sorted_days):
    best = run = 1
    for prev, cur in zip(sorted_days, sorted_days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        best = max(best, run)
    return best if sorted_days else 0


def _rhythm(commits):
    """Activity buckets: weekly, monthly, or (grouped) yearly as the
    span grows, capped near 120 buckets so bars stay visible.
    Returns (label, [(bucket_start_date, count), ...]) covering the
    full range including empty buckets, so gaps stay visible. One
    outlier timestamp (an imported 1970 commit, a clock-skewed
    far-future date) must not stretch the chart into hundreds of
    invisible bars — or crash it at the calendar's edge."""
    dates = [c["date"] for c in commits]
    first, last = min(dates), max(dates)
    if (last - first).days <= 371:
        start = first - datetime.timedelta(days=first.weekday())
        key = lambda d: d - datetime.timedelta(days=d.weekday())
        counts = collections.Counter(key(d) for d in dates)
        buckets, cur, end = [], start, key(last)
        while True:
            buckets.append((cur, counts.get(cur, 0)))
            if cur >= end:
                break
            cur += datetime.timedelta(days=7)
        return "commits per week", buckets
    months = (last.year - first.year) * 12 + last.month - first.month + 1
    if months <= 120:
        key = lambda d: d.replace(day=1)
        counts = collections.Counter(key(d) for d in dates)
        buckets, cur, end = [], key(first), key(last)
        while True:
            buckets.append((cur, counts.get(cur, 0)))
            if cur >= end:
                break
            cur = (cur.replace(day=28)
                   + datetime.timedelta(days=4)).replace(day=1)
        return "commits per month", buckets
    years = last.year - first.year + 1
    group = -(-years // 120)  # ceil: keep bucket count <= 120
    def bucket_year(d):
        return first.year + (d.year - first.year) // group * group
    counts = collections.Counter(bucket_year(d) for d in dates)
    buckets = [(datetime.date(y, 1, 1), counts.get(y, 0))
               for y in range(first.year, last.year + 1, group)]
    label = ("commits per year" if group == 1
             else f"commits per {group} years")
    return label, buckets


# ----------------------------------------------------------------- svg

W, H = 1200, 630
BG, PANEL, INK, MUTED = "#171310", "#221c17", "#f3e9dc", "#b8a893"
ACCENTS = ["#e07a5f", "#e9c46a", "#81b29a", "#f2cc8f", "#bc6c25"]
FONT = "font-family=\"'Segoe UI',Helvetica,Arial,sans-serif\""


def _char_width(ch):
    # Combining marks, variation selectors, and joiners add no
    # width of their own: counting them double truncated accented
    # and emoji-joined names far earlier than the panel required.
    if unicodedata.combining(ch) or ch in "\u200c\u200d\ufe0e\ufe0f":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def _display_width(text):
    return sum(_char_width(ch) for ch in text)


def _truncate(text, limit):
    """Truncate to a display width (CJK glyphs count double, so a
    long Chinese author name cannot overflow its panel)."""
    if _display_width(text) <= limit:
        return text
    out, width = [], 0
    for ch in text:
        w = _char_width(ch)
        if width + w > limit - 1:
            break
        out.append(ch)
        width += w
    # Never leave a dangling joiner where the next glyph was cut.
    return "".join(out).rstrip("\u200d") + "…"


# Bidi overrides/isolates and BOM: valid XML, but they reorder the
# rendered poster text (an author named "Ada<U+202E>gnp" displays
# backwards) — a spoofing trick, not a name. ZWJ/ZWNJ stay: emoji
# sequences and Persian/Arabic names need them.
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069\ufeff]")


def _clean(text, limit=None):
    # Control characters (from a filename, author, or --title) are
    # invalid in XML 1.0 and would make the whole SVG unrenderable.
    # Lone surrogates (a non-UTF-8 --title or directory name passed
    # through argv) crash the UTF-8 write with a traceback; show
    # the replacement character instead.
    text = re.sub(r"[\ud800-\udfff]", "\ufffd", str(text))
    text = _BIDI.sub("", text)
    text = re.sub(r"[\x00-\x1f\x7f\ufffe\uffff]", " ", text)
    if limit:
        text = _truncate(text, limit)
    return text


def _esc(text, limit=None):
    return html.escape(_clean(text, limit), quote=True)


def _est_em(text):
    """Rough rendered width in ems for the poster's font stack.
    Display-width truncation alone cannot keep a title of wide
    capitals ("W" is ~0.95em, not 0.55) or a long LINES value
    inside its panel; this estimate decides when to squeeze."""
    total = 0.0
    for ch in text:
        if _char_width(ch) == 0:
            continue
        if unicodedata.east_asian_width(ch) in "WF":
            total += 1.0
        elif ch in "WM":
            total += 0.95
        elif ch.isupper():
            total += 0.72
        elif ch.isdigit():
            total += 0.60
        elif ch == " ":
            total += 0.30
        elif ch in ".,:;|!'/":
            total += 0.35
        elif ch in "+-−":
            total += 0.60
        else:
            total += 0.55
    return total


def _text(x, y, s, size, fill=INK, weight="normal", anchor="start",
          spacing=None, limit=None, max_width=None):
    plain = _clean(s, limit)
    extra = f' letter-spacing="{spacing}"' if spacing else ""
    if max_width and _est_em(plain) * size > max_width:
        # Squeeze only text that would overflow; short labels keep
        # their natural spacing (and the demo poster stays stable).
        extra += (f' textLength="{max_width:.0f}" '
                  f'lengthAdjust="spacingAndGlyphs"')
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" '
            f'font-weight="{weight}" text-anchor="{anchor}"{extra} '
            f'{FONT}>{html.escape(plain, quote=True)}</text>')


def _bars(x, y, w, rows, color_offset=0):
    """Horizontal labelled bars. rows: [(label, value), ...]"""
    out = []
    if not rows:
        return [_text(x, y + 16, "no data", 15, MUTED)]
    top = max(v for _, v in rows) or 1
    for i, (label, value) in enumerate(rows):
        ry = y + i * 34
        out.append(_text(x, ry + 15, label, 15, limit=34,
                         max_width=w - 76))
        bw = max(4, (w - 90) * value / top)
        out.append(f'<rect x="{x}" y="{ry + 20}" width="{bw:.1f}" '
                   f'height="7" rx="3.5" '
                   f'fill="{ACCENTS[(i + color_offset) % len(ACCENTS)]}"/>')
        out.append(_text(x + w, ry + 15, f"{value:,}", 15, MUTED,
                         anchor="end", max_width=68))
    return out


def render_svg(title, stats, note=None):
    label, buckets = stats["rhythm"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" '
        f'height="{H}" viewBox="0 0 {W} {H}" role="img">',
        f'<title>{_esc(title, 44)} — git history poster</title>',
        f'<rect width="{W}" height="{H}" fill="{BG}"/>',
        f'<rect x="0" y="0" width="{W}" height="8" fill="{ACCENTS[0]}"/>',
        _text(56, 78, title, 44, weight="bold", limit=44,
              max_width=W - 112),
        _text(56, 112,
              f"{stats['first'].isoformat()} → {stats['last'].isoformat()}"
              f"   ·   painted by RepoFresco"
              + (f"   ·   {note}" if note else ""), 17, MUTED,
              max_width=W - 112),
    ]
    cards = [
        ("COMMITS", f"{stats['total']:,}"),
        ("AUTHORS", f"{len(stats['authors']):,}"),
        ("ACTIVE DAYS", f"{stats['active_days']:,}"),
        ("LONGEST STREAK", f"{stats['longest_streak']}d"),
        ("LINES", f"+{stats['added']:,} / −{stats['deleted']:,}"),
    ]
    cw = (W - 112 - 4 * 16) / 5
    for i, (k, v) in enumerate(cards):
        x = 56 + i * (cw + 16)
        parts.append(f'<rect x="{x:.0f}" y="136" width="{cw:.0f}" '
                     f'height="84" rx="12" fill="{PANEL}"/>')
        parts.append(_text(x + 18, 166, k, 12, MUTED, spacing="1.5"))
        # Shrink to fit instead of truncating: a truncated LINES
        # value ("+20,987,654,130 /…") silently hides the deleted
        # count of exactly the large repos that need the poster.
        vsize = 25
        if _est_em(v) * vsize > cw - 36:
            vsize = max(13, int((cw - 36) / _est_em(v)))
        parts.append(_text(x + 18, 200, v, vsize, weight="bold",
                           limit=48, max_width=cw - 36))

    # Rhythm chart (left, wide)
    px, py, pw, ph = 56, 248, 660, 250
    parts.append(f'<rect x="{px}" y="{py}" width="{pw}" height="{ph}" '
                 f'rx="12" fill="{PANEL}"/>')
    parts.append(_text(px + 22, py + 34, "RHYTHM", 12, MUTED,
                       spacing="1.5"))
    parts.append(_text(px + pw - 22, py + 34, label, 13, MUTED,
                       anchor="end"))
    peak = max((c for _, c in buckets), default=0) or 1
    chart_w, chart_h = pw - 44, ph - 96
    slot = chart_w / max(len(buckets), 1)
    bw = max(2.0, slot * 0.68)
    base = py + ph - 40
    for i, (day, count) in enumerate(buckets):
        bh = chart_h * count / peak
        x = px + 22 + i * slot + (slot - bw) / 2
        color = ACCENTS[0] if count == peak else ACCENTS[2]
        parts.append(f'<rect x="{x:.1f}" y="{base - bh:.1f}" '
                     f'width="{bw:.1f}" height="{max(bh, 2):.1f}" '
                     f'rx="2" fill="{color}" opacity="0.92">'
                     f'<title>{day.isoformat()}: {count}</title></rect>')
    parts.append(_text(px + 22, base + 24, buckets[0][0].isoformat(),
                       12, MUTED))
    parts.append(_text(px + pw - 22, base + 24,
                       buckets[-1][0].isoformat(), 12, MUTED,
                       anchor="end"))
    parts.append(_text(px + 118, py + 34, f"peak {peak}", 13, MUTED))

    # Authors + hotspots (right column)
    rx, rw = 740, 404
    parts.append(f'<rect x="{rx}" y="{py}" width="{rw}" height="{ph}" '
                 f'rx="12" fill="{PANEL}"/>')
    parts.append(_text(rx + 22, py + 34, "AUTHORS", 12, MUTED,
                       spacing="1.5"))
    parts.extend(_bars(rx + 22, py + 46, rw - 44, stats["authors"][:6]))

    hy = 522
    parts.append(_text(56, hy, "FILE HOTSPOTS", 12, MUTED, spacing="1.5"))
    hot = stats["hotspots"][:3]
    parts.append(_text(56, hy + 28,
                       "   ·   ".join(f"{_truncate(_clean(p), 37)} ({n})"
                                       for p, n in hot) or "no files",
                       16, max_width=W - 112))
    parts.append(_text(
        56, hy + 62,
        f"busiest day {stats['busiest_day'].isoformat()} "
        f"({stats['busiest_count']} commits)   ·   "
        f"first commit {stats['first'].isoformat()}   ·   "
        f"latest {stats['last'].isoformat()}", 15, MUTED,
        max_width=W - 112))
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


# ----------------------------------------------------------------- cli

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # A typo'd flag should say what was probably meant, not
        # just dump usage at a first-time user.
        m = re.search(r"unrecognized arguments: (--[\w-]+)", message)
        if m:
            known = [a for act in self._actions
                     for a in act.option_strings if a.startswith("--")]
            close = difflib.get_close_matches(m.group(1), known, n=1)
            if close:
                message += f" (did you mean {close[0]}?)"
        super().error(message)


def main(argv=None):
    # `repofresco -o - | head` must die quietly, not traceback.
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    ap = _Parser(
        prog="repofresco", allow_abbrev=False,
        description="Turn a local git history into an SVG poster.")
    ap.add_argument("repo", nargs="?", default=None,
                    help="path to a git repository (default: .)")
    ap.add_argument("-o", "--output", default="repofresco.svg",
                    help="output SVG path (default: repofresco.svg; "
                         "'-' for stdout)")
    ap.add_argument("--title", help="poster title "
                    "(default: repository directory name)")
    ap.add_argument("--demo", action="store_true",
                    help="render synthetic sample data instead of a repo")
    ap.add_argument("--version", action="version",
                    version=f"repofresco {__version__}")
    args = ap.parse_args(argv)
    if args.demo and args.repo is not None:
        # Silently ignoring the repo would hand back a poster of
        # synthetic data that looks like the user's own project.
        ap.error("--demo renders synthetic sample data and takes no "
                 "REPO; drop one of them")
    if not args.output:
        ap.error("--output needs a path (or '-' for stdout)")
    repo = args.repo or "."

    note = None
    try:
        if args.demo:
            commits = demo_commits()
            title = (args.title or "").strip() or "demo-repository"
        else:
            commits = read_history(repo)
            title = (args.title or "").strip() or repo_title(repo)
            if is_shallow(repo):
                note = "shallow clone — history truncated"
                print("repofresco: warning: shallow clone; the poster "
                      "only covers the fetched history "
                      "(`git fetch --unshallow` for the full story)",
                      file=sys.stderr)
    except RepoFrescoError as exc:
        print(f"repofresco: error: {exc}", file=sys.stderr)
        return 2

    svg = render_svg(title, compute_stats(commits), note=note)
    if args.output == "-":
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is not None:
            buffer.write(svg.encode("utf-8"))
        else:
            sys.stdout.write(svg)
    else:
        try:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(svg)
        except OSError as exc:
            if isinstance(exc, IsADirectoryError) or os.path.isdir(args.output):
                why = ("that is a directory — give a file path, "
                       "e.g. -o poster.svg")
            elif isinstance(exc, FileNotFoundError):
                parent = os.path.dirname(
                    os.path.abspath(args.output))
                why = (f"the directory {parent} does not exist — "
                       f"create it or choose another -o path")
            elif isinstance(exc, PermissionError):
                why = "permission denied — choose a writable -o path"
            else:
                why = exc.strerror or str(exc)
            print(f"repofresco: error: cannot write {args.output}: "
                  f"{why}", file=sys.stderr)
            return 2
        noun = "commit" if len(commits) == 1 else "commits"
        print(f"wrote {args.output} "
              f"({len(commits)} {noun}, {len(svg.encode())} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
