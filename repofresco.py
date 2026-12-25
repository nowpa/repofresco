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
import hashlib
import heapq
import html
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

# On `main` between releases this carries a .dev0 suffix so
# `--version` never claims unreleased code is the last release.
__version__ = "0.1.2.dev0"


class RepoFrescoError(Exception):
    """User-facing failure (bad path, not a repo, empty history)."""


# NUL separates header fields and numstat entries (`git log -z`):
# author names, subjects, and filenames can all contain the usual
# control-character separators (\x1f/\x1e), tabs, and newlines, but
# none of them can contain NUL. The subject is not read at all —
# the poster never shows it, and reading it only added a way for a
# crafted subject to corrupt parsing.
_SEP = "\x00"


# ------------------------------------------------------------------ git
#
# Trust boundary: the repository being painted may be untrusted (an
# extracted archive carries its own .git/config), and the caller's
# environment may point git somewhere else entirely. So every git
# invocation runs with a scrubbed environment and pinned config:
#
# - GIT_* is stripped: GIT_DIR/GIT_WORK_TREE would silently paint a
#   different repository than the REPO argument, GIT_CONFIG_* could
#   inject config, GIT_PAGER/GIT_EXTERNAL_DIFF could run commands.
# - GIT_NO_LAZY_FETCH=1: a partial clone must never turn "no
#   network, ever" into a promisor fetch; missing objects are an
#   error the user resolves explicitly.
# - GIT_NO_REPLACE_OBJECTS=1: replace refs rewrite history; the
#   poster shows the raw objects, not the replaced view.
# - -c pins neutralize repo config that could execute commands
#   (log.showSignature + gpg.program, diff.external, textconv
#   drivers via --no-textconv, fsmonitor, credential helpers,
#   transport protocols) or change the numbers (diff.renames,
#   log.mailmap). LC_ALL=C keeps git's error messages matchable.

_GIT_CONFIG = [
    "core.quotepath=false",
    "log.showSignature=false",
    "log.mailmap=true",
    "diff.renames=true",
    "diff.external=",
    "core.pager=cat",
    "pager.log=false",
    "protocol.allow=never",
    "credential.helper=",
    "core.fsmonitor=",
    "i18n.logOutputEncoding=UTF-8",
    "i18n.commitEncoding=UTF-8",
    "diff.renameLimit=1000",
    "diff.algorithm=myers",
    "diff.indentHeuristic=true",
    "log.showRoot=true",
    "color.ui=never",
    "core.commitGraph=false",
    "core.multiPackIndex=false",
    "diff.ignoreSubmodules=none",
    "submodule.recurse=false",
    "trace2.eventTarget=",
    "trace2.perfTarget=",
    "trace2.normalTarget=",
    "diff.submodule=short",
    "core.hooksPath=/dev/null",
    "core.alternateRefsCommand=",
    "protocol.https.allow=never",
    "protocol.http.allow=never",
    "protocol.ssh.allow=never",
    "protocol.git.allow=never",
    "protocol.file.allow=never",
    # HEAD's committed .mailmap wins over a dirty worktree copy;
    # an extra mailmap.file from repo config is disabled.
    "mailmap.blob=HEAD:.mailmap",
    "mailmap.file=/dev/null",
    "core.attributesFile=/dev/null",
]


def _git_env():
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("GIT_")}
    env.update({
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        # Binary/text attributes come from HEAD's tree, not a
        # dirty .gitattributes (git >= 2.40; older git ignores
        # this and may use the worktree file).
        "GIT_ATTR_SOURCE": "HEAD",
        # Grafts silently truncate history like replace refs.
        "GIT_GRAFT_FILE": "/dev/null",
        "LC_ALL": "C",
        "LANGUAGE": "C",
    })
    return env


def _git_cmd(repo, *args):
    cmd = ["git", "--no-pager", "--no-optional-locks"]
    for setting in _GIT_CONFIG:
        cmd += ["-c", setting]
    return cmd + ["-C", repo, *args]


def _git_ok(repo, *args):
    """Run a read-only git query; return stripped stdout or None.

    Decoded with surrogateescape so non-UTF-8 paths/names stay
    distinct instead of collapsing into the same U+FFFD string."""
    try:
        proc = subprocess.run(_git_cmd(repo, *args),
                              capture_output=True, text=True,
                              encoding="utf-8",
                              errors="surrogateescape",
                              env=_git_env(), timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


# ---------------------------------------------------------------- data

_EPOCH = datetime.date(1970, 1, 1)


def _date_from_timestamp(ts):
    """UTC calendar date of a Unix timestamp, clamped to the range
    Python can represent. Bucketing by UTC author date (not the
    author's local date) keeps earliest/latest honest: a commit at
    2025-01-02T00:30+14:00 happened before one at
    2025-01-01T12:00-12:00, and local dates alone invert them."""
    days = ts // 86400
    ordinal = min(datetime.date.max.toordinal(),
                  max(datetime.date.min.toordinal(),
                      _EPOCH.toordinal() + days))
    return datetime.date.fromordinal(ordinal)


def _parse_date(text):
    """Author date as a `datetime.date`. Accepts a Unix timestamp
    (what `git log %at` emits) or an ISO date; out-of-range years
    from imported/crafted histories are clamped instead of
    dropping the commit — a year-10000-only repository must not
    claim to have no commits."""
    text = text.strip()
    if re.fullmatch(r"-?\d+", text) and len(text) <= 18:
        return _date_from_timestamp(int(text))
    m = re.match(r"(-?\d+)-(\d{1,2})-(\d{1,2})", text)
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


def _parse_tokens(tokens):
    """Yield commit dicts from an iterable of NUL-separated tokens
    in `git log -z --numstat` format (see parse_log). Streaming:
    tokens are consumed lazily so a huge history is aggregated,
    never held whole in memory."""
    it = iter(tokens)
    pending = []

    def next_token():
        if pending:
            return pending.pop()
        return next(it, None)

    while True:
        sha = next_token()
        if sha is None:
            return
        sha = sha.strip()
        if not sha:
            continue
        author = next_token()
        email = next_token()
        date_s = next_token()
        if author is None or email is None or date_s is None:
            return
        date = _parse_date(date_s)
        files, renames, added, deleted, binary = [], [], 0, 0, 0
        first_entry = True
        while True:
            entry = next_token()
            if entry is None or entry == "":
                break
            if first_entry and entry.startswith("\n"):
                entry = entry[1:]
            first_entry = False
            parts = entry.split("\t", 2)
            if len(parts) < 3:
                continue
            a, d, path = parts
            if not path:  # rename: old and new follow as tokens
                old = next_token()
                new = next_token()
                if old is None or new is None:
                    break
                path = new
                if old and new:
                    renames.append((old, new))
            # Real git counts fit easily; the length guard keeps a
            # crafted stream from building a giant int.
            if a == "-" and d == "-":
                binary += 1
            if a.isdigit() and len(a) <= 15:
                added += int(a)
            if d.isdigit() and len(d) <= 15:
                deleted += int(d)
            if path:
                files.append(path)
        if date is None:
            continue
        yield {
            "sha": sha,
            "author": author.strip() or "(unknown)",
            "email": email.strip(),
            "date": date,
            "subject": "",
            "files": files,
            "renames": renames,
            "added": added,
            "deleted": deleted,
            "binary": binary,
        }


def parse_log(text):
    """Parse `git log -z --numstat` output in our NUL format.

    Per commit: sha, author, author timestamp (NUL-separated),
    then numstat entries (added<TAB>deleted<TAB>path; binary
    files show '-'), each NUL-terminated, then an empty token. A
    rename entry has an empty path and is followed by the old and
    new path as separate tokens — so a file literally named
    "a => b.txt" or "dir/{old => new}/f" is a hotspot under its
    real name, not mangled into "b.txt" / "dir/new/f" by rename
    guessing. Paths arrive raw (no C-quoting) under -z, so
    tab/newline/quote and non-ASCII names need no unquoting.
    Returns commit dicts, newest first (git's order)."""
    return list(_parse_tokens(text.split(_SEP)))


def is_shallow(repo):
    """True for a shallow clone, whose poster would otherwise
    present truncated history as the whole story."""
    return _git_ok(repo, "rev-parse",
                   "--is-shallow-repository") == "true"


def shallow_shas(repo):
    """Boundary commits of a shallow clone. git diffs them against
    the empty tree, so their numstat counts the whole tree as
    added; the poster excludes their file/line counts (the commit
    itself still counts) instead of inflating LINES."""
    path = _git_ok(repo, "rev-parse", "--git-path", "shallow")
    if not path:
        return frozenset()
    if not os.path.isabs(path):
        path = os.path.join(repo, path)
    try:
        with open(path, encoding="utf-8",
                  errors="surrogateescape") as fh:
            return frozenset(line.strip() for line in fh
                             if line.strip())
    except OSError:
        return frozenset()


def other_ref_commits(repo):
    """Commits on branches/tags/remotes/stash that HEAD cannot
    reach. The poster paints HEAD's history; unmerged work must
    be labelled, not silently omitted."""
    heads = []
    listing = _git_ok(repo, "worktree", "list", "--porcelain",
                      "-z")
    if listing:
        for field in listing.split("\x00"):
            if field.startswith("HEAD "):
                heads.append(field[5:].strip())
    out = _git_ok(repo, "rev-list", "--count", "--branches",
                  "--tags", "--remotes", *heads,
                  "--not", "HEAD")
    try:
        return int(out) if out is not None else 0
    except ValueError:
        return 0


def stash_present(repo):
    """A stash is work HEAD cannot reach; its internal parent
    commits make a commit count misleading, so it is reported
    as present/absent rather than counted."""
    return _git_ok(repo, "rev-parse", "--verify", "-q",
                   "refs/stash") is not None


def _validate_repo(repo):
    if repo == "":
        raise RepoFrescoError(
            "REPO must not be empty — omit it to use the current "
            "directory, or pass a repository path")
    if repo == "-":
        raise RepoFrescoError(
            "'-' is not a repository path (it means stdout for "
            "-o); pass the directory, e.g. ./- if it is really "
            "named '-'")
    if not os.path.exists(repo):
        raise RepoFrescoError(
            f"no such directory: {repo} (check the path; omit "
            f"REPO to use the current directory)")
    if not os.path.isdir(repo):
        raise RepoFrescoError(
            f"not a directory: {repo} is a file — pass the "
            f"repository directory that contains it")
    # A deinitialized submodule is an empty directory inside the
    # parent repo; git would happily paint the parent instead.
    top = _git_ok(repo, "rev-parse", "--show-toplevel")
    if top:
        try:
            rel = os.path.relpath(os.path.realpath(repo),
                                  os.path.realpath(top))
        except ValueError:
            rel = ".."  # different Windows drive: not inside
        if rel not in (".", "") and not rel.startswith("..") \
                and not os.path.exists(os.path.join(repo, ".git")):
            stage = _git_ok(top, "ls-files", "-s", "--",
                            f":(literal){rel}")
            if stage and stage.startswith("160000"):
                raise RepoFrescoError(
                    f"{repo} is a submodule that is not "
                    f"initialized — run `git submodule update "
                    f"--init -- {rel}` in {top} first, or pass "
                    f"the parent repository to paint that instead")


_TOKEN_CAP = 256 * 1024  # bytes kept per token; see _token_reader


def _token_reader(stream, out_queue):
    """Split git's stdout into NUL-separated tokens on a thread,
    so the main thread can enforce the timeout while aggregating.
    A single token (author, path) is capped: beyond the cap only
    a hash of the remainder is kept, so a crafted megabyte-long
    name cannot blow up memory but stays distinct."""
    buf = bytearray()
    overflow = None  # hashlib object once the cap is exceeded
    try:
        while True:
            chunk = stream.read1(65536) \
                if hasattr(stream, "read1") else stream.read(65536)
            if not chunk:
                break
            start = 0
            while True:
                idx = chunk.find(b"\x00", start)
                if idx < 0:
                    piece = chunk[start:]
                    if overflow is not None:
                        overflow.update(piece)
                    elif len(buf) + len(piece) > _TOKEN_CAP:
                        keep = _TOKEN_CAP - len(buf)
                        buf += piece[:keep]
                        overflow = hashlib.sha1(piece[keep:])
                    else:
                        buf += piece
                    break
                piece = chunk[start:idx]
                if overflow is not None:
                    overflow.update(piece)
                    token = bytes(buf) + b"\xe2\x80\xa6#" \
                        + overflow.hexdigest()[:8].encode()
                    overflow = None
                elif len(buf) + len(piece) > _TOKEN_CAP:
                    keep = _TOKEN_CAP - len(buf)
                    digest = hashlib.sha1(piece[keep:]).hexdigest()
                    token = bytes(buf) + piece[:keep] \
                        + b"\xe2\x80\xa6#" + digest[:8].encode()
                else:
                    token = bytes(buf) + piece
                buf = bytearray()
                out_queue.put(token.decode("utf-8",
                                           "surrogateescape"))
                start = idx + 1
        if buf or overflow is not None:
            token = bytes(buf)
            if overflow is not None:
                token += b"\xe2\x80\xa6#" \
                    + overflow.hexdigest()[:8].encode()
            out_queue.put(token.decode("utf-8", "surrogateescape"))
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _log_command(repo):
    # %aN/%aE (not %an/%ae): respect .mailmap, so a renamed
    # author is not counted as two people on their own poster;
    # the email distinguishes same-named different people. %at:
    # author timestamp, bucketed by UTC date. No --cc here:
    # `--cc --numstat` is a first-parent diff, so a clean merge
    # would double-count the branch it merged. Evil-merge extras
    # come from the combined-diff pass below. --no-ext-diff /
    # --no-textconv: repo config/attributes must not run
    # commands. --find-renames with diff.renames=true pinned:
    # rename detection on, copy detection off (a copy's source
    # keeps its own hotspot history).
    fmt = "%x00".join(["%H", "%aN", "%aE", "%at"]) + "%x00"
    return _git_cmd(repo, "log", "--numstat", "-z", "--no-color",
                    "--no-diff-merges", "--topo-order",
                    "--no-ext-diff", "--no-textconv",
                    "--find-renames=50%",
                    f"--pretty=format:{fmt}")


def _segment_reader(stream, out_queue):
    """Split a byte stream into (text, delimiter) segments on
    NUL and newline, capping each segment. Used for the
    combined-diff pass, whose raw entries are NUL-separated and
    whose patch lines are newline-separated in one stream."""
    buf = bytearray()
    capped = False
    try:
        while True:
            chunk = stream.read1(65536) \
                if hasattr(stream, "read1") else stream.read(65536)
            if not chunk:
                break
            start = 0
            while start < len(chunk):
                idx_nul = chunk.find(b"\x00", start)
                idx_nl = chunk.find(b"\n", start)
                candidates = [i for i in (idx_nul, idx_nl)
                              if i >= 0]
                if not candidates:
                    piece = chunk[start:]
                    if len(buf) < 8192:
                        buf += piece[:8192 - len(buf)]
                    capped = True
                    break
                idx = min(candidates)
                piece = chunk[start:idx]
                if len(buf) < 8192:
                    buf += piece[:8192 - len(buf)]
                out_queue.put((bytes(buf).decode(
                    "utf-8", "surrogateescape"),
                    chr(chunk[idx])))
                buf = bytearray()
                capped = False
                start = idx + 1
        if buf:
            out_queue.put((bytes(buf).decode(
                "utf-8", "surrogateescape"), ""))
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _git_stream(repo, cmd, deadline, reader, warnings=None):
    """Yield items from a git subprocess, enforcing the shared
    deadline and classifying failures as RepoFrescoError."""
    errfile = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=errfile, env=_git_env())
    except FileNotFoundError:
        raise RepoFrescoError("`git` binary not found on PATH")
    items = queue.Queue(maxsize=1024)
    threading.Thread(target=reader, args=(proc.stdout, items),
                     daemon=True).start()
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                raise RepoFrescoError(
                    "git log timed out after 120 seconds (very "
                    "large history?)")
            try:
                item = items.get(timeout=min(remaining, 5))
            except queue.Empty:
                if proc.poll() is not None and items.empty():
                    break
                continue
            if item is None:
                break
            yield item
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    errfile.seek(0)
    stderr_text = errfile.read(65536).decode(
        "utf-8", "surrogateescape")
    if proc.returncode != 0:
        raise _classify_log_failure(repo, stderr_text)
    if warnings is not None:
        for line in stderr_text.splitlines():
            if line.startswith("warning:") \
                    and line not in warnings:
                warnings.append(line)


def _evil_merge_commits(repo, deadline, boundary_shas,
                        warnings=None):
    """Yield stats-only pseudo-commits for merge resolutions.

    A clean merge's combined diff is empty (the branch commits
    already counted its changes). An "evil merge" — extra edits
    made while resolving — shows up in `git log --merges --cc`
    as raw entries plus a combined patch; count its added lines
    ('++...' = added vs every parent), deleted lines (the most
    any single parent lost), and touched files."""
    cmd = _git_cmd(repo, "log", "--merges", "--cc", "--raw",
                   "-z", "-p", "--no-color", "--topo-order",
                   "--no-ext-diff", "--no-textconv",
                   "--pretty=format:%x00%H%x00")
    segments = _git_stream(repo, cmd, deadline, _segment_reader,
                           warnings=warnings)
    current = None

    def finish(cur):
        if cur is None or cur["sha"] in boundary_shas:
            return None
        # Combined raw shows a resolution rename as AA new +
        # DD old; exactly one of each is treated as rename
        # lineage (documented heuristic).
        added_files = cur.pop("added_files", [])
        deleted_files = cur.pop("deleted_files", [])
        if len(added_files) == 1 and len(deleted_files) == 1:
            cur["renames"].append(
                (deleted_files[0], added_files[0]))
            cur["files"] = [f for f in cur["files"]
                            if f != deleted_files[0]]
        if not cur["files"] and not cur["added"] \
                and not any(cur["deleted_cols"]):
            return None
        return {"sha": cur["sha"], "author": "", "email": "",
                "date": datetime.date(1970, 1, 1), "subject": "",
                "files": cur["files"],
                "renames": cur.get("renames", []),
                "added": cur["added"],
                "deleted": max(cur["deleted_cols"] or [0]),
                "binary": cur["binary"], "stats_only": True}

    pending_path = 0
    for text, delim in segments:
        if delim == "\x00" and text == "":
            # Possible commit header: next segment is the sha.
            # (Patch lines end with newline, raw entries are
            # non-empty, so an empty NUL segment only occurs at
            # header boundaries and before the patch body.)
            continue
        if pending_path and delim == "\x00":
            if text:
                current["paths"].append(text)
            pending_path -= 1
            if pending_path == 0:
                paths = current.pop("paths")
                current["paths"] = []
                if paths:
                    current["files"].append(paths[0])
                    status = current.get("status", "")
                    if status and all(ch == "A" for ch in status):
                        current["added_files"].append(paths[0])
                    if status and all(ch == "D" for ch in status):
                        current["deleted_files"].append(paths[0])
            continue
        if delim == "\x00" and re.fullmatch(r"[0-9a-f]{40,64}",
                                             text):
            done = finish(current)
            if done:
                yield done
            current = {"sha": text, "files": [], "renames": [],
                       "paths": [], "added_files": [],
                       "deleted_files": [], "added": 0,
                       "deleted_cols": [], "binary": 0,
                       "width": 2, "in_hunk": False}
            pending_path = 0
            continue
        if current is None:
            continue
        if delim == "\x00" and text.startswith(":"):
            status = text.rsplit(" ", 1)[-1]
            # Combined raw never emits R/C entries (a rename is
            # AA + DD); each entry carries exactly one path.
            pending_path = 1
            current["status"] = status
            current["paths"] = []
            continue
        if delim == "\n":
            if text.startswith("diff --cc") or \
                    text.startswith("diff --combined"):
                current["in_hunk"] = False
            elif text.startswith("Binary files"):
                current["binary"] += 1
            else:
                m = re.match(r"(@{3,}) ", text)
                if m:
                    current["width"] = len(m.group(1)) - 1
                    current["in_hunk"] = True
                elif current["in_hunk"] and \
                        len(text) >= current["width"]:
                    prefix = text[:current["width"]]
                    if all(ch == "+" for ch in prefix):
                        current["added"] += 1
                    cols = current["deleted_cols"]
                    while len(cols) < current["width"]:
                        cols.append(0)
                    if "+" not in prefix:
                        # '-+'/' +-' lines survive in the
                        # result; only lines absent from the
                        # result count as deleted.
                        for i, ch in enumerate(prefix):
                            if ch == "-":
                                cols[i] += 1
    done = finish(current)
    if done:
        yield done


def _classify_log_failure(repo, stderr_text):
    err_lines = stderr_text.strip().splitlines()
    detail = _sanitize_terminal(err_lines[0]) if err_lines \
        else "git log failed"
    if "dubious ownership" in stderr_text:
        # git refuses repos owned by another user (shared drive,
        # extracted archive); "not a git repository" would send
        # the user debugging the wrong thing.
        return RepoFrescoError(
            f"git refuses this repository (dubious ownership): "
            f"{repo} — if you trust it, run: git config --global "
            f"--add safe.directory {os.path.abspath(repo)}")
    if "does not have any commits" in stderr_text or \
            "unknown revision" in stderr_text or \
            "bad default revision" in stderr_text or \
            "ambiguous argument 'HEAD'" in stderr_text:
        # HEAD may be unborn (fresh orphan branch) while other
        # refs hold the real history — say so instead of claiming
        # the repository is empty. A bare repo cannot check out a
        # branch, so its next step differs.
        if _git_ok(repo, "for-each-ref", "--count=1"):
            if _git_ok(repo, "rev-parse",
                       "--is-bare-repository") == "true":
                return RepoFrescoError(
                    f"HEAD has no commits (unborn branch?) in "
                    f"bare repository {repo}, but other refs do "
                    f"— point HEAD at a branch with history "
                    f"(`git -C {repo} symbolic-ref HEAD "
                    f"refs/heads/<branch>`) and retry")
            return RepoFrescoError(
                f"HEAD has no commits (unborn/orphan branch?) in "
                f"{repo}, but other refs do — check out a "
                f"branch with history and retry")
        return RepoFrescoError(
            f"repository has no commits yet: {repo}")
    if "missing" in stderr_text or "unable to read" in stderr_text \
            or "promisor" in stderr_text:
        # Partial clone with objects not fetched. Lazy fetching is
        # disabled on purpose: RepoFresco never uses the network.
        return RepoFrescoError(
            f"repository {repo} is missing objects (partial "
            f"clone?) and RepoFresco never fetches — fetch the "
            f"missing history yourself first (e.g. `git -C {repo} "
            f"fetch --refetch` or a full clone), then retry")
    return RepoFrescoError(f"not a git repository: {repo} ({detail})")


def read_stats(repo, progress=None):
    """Stream HEAD's history and return aggregated stats.

    Raises RepoFrescoError with a plain-language message and the
    next step to try."""
    _validate_repo(repo)
    boundary = shallow_shas(repo) if is_shallow(repo) \
        else frozenset()
    deadline = time.monotonic() + 120
    git_warnings = []
    main = _parse_tokens(_git_stream(repo, _log_command(repo),
                                     deadline, _token_reader,
                                     warnings=git_warnings))
    evil = _evil_merge_commits(repo, deadline, boundary,
                               warnings=git_warnings)

    def chained():
        # Evil-merge extras are yielded at their merge commit's
        # position in history, so rename lineage registration
        # applies to older commits only.
        evil_iter = iter(evil)
        pending = next(evil_iter, None)
        for commit in main:
            yield commit
            while pending is not None and \
                    pending["sha"] == commit["sha"]:
                yield pending
                pending = next(evil_iter, None)
        while pending is not None:
            yield pending
            pending = next(evil_iter, None)

    stats = compute_stats(chained(), boundary_shas=boundary,
                          progress=progress)
    stats["git_warnings"] = git_warnings
    if stats["total"] == 0:
        raise RepoFrescoError(
            f"repository has no commits yet: {repo}")
    return stats


def read_history(repo):
    """Return the commit list for `repo` (materialized; the CLI
    streams via read_stats instead). Kept for tests/tools."""
    _validate_repo(repo)
    try:
        proc = subprocess.run(_log_command(repo),
                              capture_output=True, text=True,
                              encoding="utf-8",
                              errors="surrogateescape",
                              env=_git_env(), timeout=120)
    except FileNotFoundError:
        raise RepoFrescoError("`git` binary not found on PATH")
    except subprocess.TimeoutExpired:
        raise RepoFrescoError(
            "git log timed out after 120 seconds (very large "
            "history?)")
    if proc.returncode != 0:
        raise _classify_log_failure(repo, proc.stderr)
    commits = parse_log(proc.stdout)
    if not commits:
        raise RepoFrescoError(
            f"repository has no commits yet: {repo}")
    return commits


def repo_title(repo):
    """Default poster title: the repository's own name, not
    wherever the user happened to stand. Running from a
    subdirectory, a linked worktree, passing the .git directory,
    or pointing at a bare clone must not title the poster "src",
    the worktree's name, ".git", or "myproj.git"."""
    given = os.path.abspath(repo)
    git_dir = _git_ok(repo, "rev-parse", "--absolute-git-dir")
    common = _git_ok(repo, "rev-parse", "--git-common-dir")
    if common and not os.path.isabs(common):
        common = os.path.normpath(os.path.join(given, common))
    if git_dir and common and \
            os.path.realpath(git_dir) != os.path.realpath(common):
        # Linked worktree: the project is the main repository
        # that owns the common dir, not this worktree's folder.
        name = os.path.basename(common)
        if name == ".git":
            name = os.path.basename(os.path.dirname(common))
        elif name.endswith(".git"):
            name = name[:-4]
        return name or "repository"
    top = _git_ok(repo, "rev-parse", "--show-toplevel")
    if top:
        # An explicit path to the root keeps its own (possibly
        # symlinked) name; a subdirectory gets the root's name.
        if os.path.realpath(given) == os.path.realpath(top):
            return os.path.basename(given) or "repository"
        return os.path.basename(top) or "repository"
    if git_dir:
        name = os.path.basename(git_dir)
        if name == ".git":  # the .git dir itself was passed
            name = os.path.basename(os.path.dirname(git_dir))
        elif name.endswith(".git"):  # bare clone: myproj.git
            name = name[:-4]
        return name or "repository"
    return os.path.basename(given) or "repository"


def demo_commits():
    """Deterministic synthetic history so the poster can be
    previewed without a repository at hand."""
    authors = ["Ada", "Ben", "Chia", "Dev"]
    files = ["src/app.py", "src/util.py", "README.md",
             "tests/test_app.py", "src/api.py", "docs/guide.md",
             "src/db.py", "pyproject.toml"]
    start = datetime.date(2025, 1, 6)
    commits = []
    # Simple LCG: same poster on every machine, no random state.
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
                "email": "",
                "date": day,
                "subject": "demo commit",
                "files": [files[rnd(len(files))]
                          for _ in range(1 + rnd(3))],
                "renames": [],
                "added": 5 + rnd(120),
                "deleted": rnd(60),
                "binary": 0,
            })
    commits.sort(key=lambda c: c["date"], reverse=True)
    return commits


# --------------------------------------------------------------- stats

_LABEL_CAP = 256


def _label_key(text):
    """Bounded counter key for an author/path label. Very long
    labels are stored truncated plus a hash of the full text, so
    memory stays bounded and two labels sharing a long prefix
    still count separately."""
    if len(text) <= _LABEL_CAP:
        return text
    digest = hashlib.sha1(
        text.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return text[:200] + "…#" + digest


def _has_surrogate(text):
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _identity_name(name):
    """Author name for identity/display: NFC, invisible format
    characters removed (ZWJ/ZWNJ kept — real names need them)."""
    name = unicodedata.normalize("NFC", name)
    name = "".join(
        ch for ch in name
        if ch not in "\u034f\ufe0e\ufe0f"
        and (ch in "\u200c\u200d"
             or unicodedata.category(ch) != "Cf"))
    # Whitespace variants (NBSP, tab, double spaces) are the
    # same author; an invisible-only name is unknown.
    return " ".join(name.split()) or "(unknown)"


def compute_stats(commits, boundary_shas=frozenset(),
                  progress=None):
    """Aggregate an iterable of commits (newest first) without
    retaining it. Memory is bounded by distinct authors, files,
    and days — not by history size."""
    per_day = collections.Counter()
    authors = collections.Counter()
    hotspots = collections.Counter()
    rename_to = {}  # old path -> canonical (final) path
    total = added = deleted = binary_touches = 0
    first = last = None
    non_utf8 = False

    def canonical(path):
        seen = {path}
        while True:
            nxt = rename_to.get(path) \
                or rename_to.get(_label_key(path))
            if nxt is None or nxt in seen:
                # A rename swap (a->b, b->a) forms a cycle; the
                # lineage label is the last distinct name, not
                # back at the start.
                return path
            seen.add(nxt)
            path = nxt

    for c in commits:
        if c.get("stats_only"):
            # Evil-merge extras: files/lines only; the merge
            # commit itself was already counted in the main pass.
            added += c["added"]
            deleted += c["deleted"]
            binary_touches += c.get("binary", 0)
            hotspots.update(
                _label_key(canonical(path))
                for path in set(c["files"]))
            non_utf8 = non_utf8 or any(
                _has_surrogate(path) for path in c["files"])
            for old, new in c.get("renames", []):
                # Register only: older touches of `old` resolve
                # to `new`; a file recreated under `old` after
                # the merge was already credited and stays put.
                rename_to[_label_key(old)] = _label_key(
                    canonical(new))
            continue
        total += 1
        if progress and total % 50000 == 0:
            progress(total)
        day = c["date"]
        per_day[day] += 1
        first = day if first is None or day < first else first
        last = day if last is None or day > last else last
        # NFC: the same author committed from macOS (NFD) and
        # Linux (NFC) is one person, not two. Invisible format
        # characters (ZWSP, bidi marks) do not make a new person
        # either. Identity is (name, email): same name with a
        # different email is a different author entry, shown
        # disambiguated; .mailmap is the merge mechanism.
        author = _identity_name(c["author"])
        non_utf8 = non_utf8 or _has_surrogate(author)
        email = unicodedata.normalize(
            "NFC", c.get("email", "")).strip().lower()
        authors[_label_key(author + "\x00" + email)] += 1
        if c["sha"] in boundary_shas:
            # Shallow boundary: git diffed it against the empty
            # tree; counting that would inflate LINES/hotspots
            # with the whole tree. The commit itself counts.
            continue
        added += c["added"]
        deleted += c["deleted"]
        binary_touches += c.get("binary", 0)
        credited = set()
        for path in c["files"]:
            non_utf8 = non_utf8 or _has_surrogate(path)
            credited.add(_label_key(canonical(path)))
        hotspots.update(sorted(credited))
        # Register renames after crediting this commit: walking
        # newest-first, earlier commits under the old name then
        # resolve to the final name, so a rename chain
        # a -> b -> c is one hotspot, not three. A file recreated
        # under the old name after the rename was already seen
        # (newer) and keeps its own count.
        # Snapshot targets before registering any of this
        # commit's renames: a swap (a->b, b->a) must resolve
        # both against the pre-swap mapping.
        pending = [(old, canonical(new))
                   for old, new in c.get("renames", [])]
        for old, target in pending:
            if old != target:
                rename_to[_label_key(old)] = _label_key(target)
    if total == 0:
        return {"total": 0, "authors": [], "author_count": 0,
                "hotspots": [], "first": None, "last": None,
                "active_days": 0, "busiest_day": None,
                "busiest_count": 0, "added": 0, "deleted": 0,
                "longest_streak": 0,
                "rhythm": ("commits per week", []),
                "hotspot_count": 0, "binary_touches": 0,
                "non_utf8_labels": False}
    # Ties go to the earliest day (documented, deterministic).
    busiest_day, busiest_count = max(
        per_day.items(),
        key=lambda kv: (kv[1], -kv[0].toordinal()))
    return {
        "total": total,
        # Only the displayed top entries are sorted out of the
        # counters; sorting every distinct author/file of a huge
        # history just to show 6/3 is wasted work.
        "authors": heapq.nlargest(6, authors.items(),
                                  key=lambda kv: kv[1]),
        "author_count": len(authors),
        "hotspots": heapq.nlargest(3, hotspots.items(),
                                   key=lambda kv: kv[1]),
        "first": first,
        "last": last,
        "active_days": len(per_day),
        "busiest_day": busiest_day,
        "busiest_count": busiest_count,
        "added": added,
        "deleted": deleted,
        "longest_streak": _longest_streak(sorted(per_day)),
        "rhythm": _rhythm(per_day),
        "hotspot_count": len(hotspots),
        "binary_touches": binary_touches,
        "non_utf8_labels": non_utf8,
    }


def _longest_streak(sorted_days):
    best = run = 1
    for prev, cur in zip(sorted_days, sorted_days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        best = max(best, run)
    return best if sorted_days else 0


def _rhythm(per_day):
    """Activity buckets: weekly, monthly, or (grouped) yearly as
    the span grows, capped near 120 buckets so bars stay visible.
    Returns (label, [(bucket_start_date, count), ...]) covering
    the full range including empty buckets, so gaps stay visible.
    One outlier timestamp (an imported 1970 commit, a clock-skewed
    far-future date) must not stretch the chart into hundreds of
    invisible bars — or crash it at the calendar's edge."""
    first, last = min(per_day), max(per_day)
    if (last - first).days <= 371:
        start = first - datetime.timedelta(days=first.weekday())
        key = lambda d: d - datetime.timedelta(days=d.weekday())
        counts = collections.Counter()
        for day, n in per_day.items():
            counts[key(day)] += n
        buckets, cur, end = [], start, key(last)
        while True:
            buckets.append((cur, counts.get(cur, 0)))
            if cur >= end:
                break
            cur += datetime.timedelta(days=7)
        return "commits per week", buckets
    months = (last.year - first.year) * 12 + last.month \
        - first.month + 1
    if months <= 120:
        key = lambda d: d.replace(day=1)
        counts = collections.Counter()
        for day, n in per_day.items():
            counts[key(day)] += n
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

    counts = collections.Counter()
    for day, n in per_day.items():
        counts[bucket_year(day)] += n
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


def _fmt(value):
    """Coordinate without float noise (736.4000000000001) or a
    pointless trailing .0."""
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _char_width(ch):
    # Combining marks, variation selectors, joiners, skin-tone
    # modifiers, and tag characters add no width of their own.
    if unicodedata.combining(ch) or ch in "\u200c\u200d\ufe0e\ufe0f" \
            or "\U0001f3fb" <= ch <= "\U0001f3ff" \
            or "\U000e0020" <= ch <= "\U000e007f" or ch == "\u20e3":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def _hangul_join(prev, ch):
    """Hangul jamo syllable structure: L + V + T, one cluster."""
    def kind(c):
        if "\u1100" <= c <= "\u115f" or "\ua960" <= c <= "\ua97c":
            return "L"
        if "\u1160" <= c <= "\u11a7" or "\ud7b0" <= c <= "\ud7c6":
            return "V"
        if "\u11a8" <= c <= "\u11ff" or "\ud7fb" <= c <= "\ud7ff":
            return "T"
        return ""
    return (kind(prev), kind(ch)) in (("L", "V"), ("L", "T"),
                                      ("V", "T"))


def _clusters(text):
    """Yield grapheme-ish clusters: base + combining marks /
    variation selectors / skin tones, ZWJ sequences kept whole,
    regional-indicator flag pairs kept together. Truncation must
    never slice a family emoji or a flag in half."""
    i, n = 0, len(text)
    while i < n:
        j = i + 1
        if "\U0001f1e6" <= text[i] <= "\U0001f1ff" and j < n \
                and "\U0001f1e6" <= text[j] <= "\U0001f1ff":
            j += 1
        while j < n:
            ch = text[j]
            if ch == "\u200d" and j + 1 < n:
                j += 2
                continue
            if unicodedata.combining(ch) == 9:
                j += 1  # Indic virama; next consonant joins below
                if j < n and text[j] != "\u200d":
                    j += 1
                continue
            if _hangul_join(text[j - 1], ch):
                j += 1
                continue
            if unicodedata.combining(ch) or _char_width(ch) == 0:
                j += 1
                continue
            break
        yield text[i:j]
        i = j


def _cluster_width(cluster):
    if "\u200d" in cluster:
        return 2 if any(_char_width(ch) == 2
                        for ch in cluster) else \
            sum(_char_width(ch) for ch in cluster)
    if len(cluster) == 2 and all(
            "\U0001f1e6" <= ch <= "\U0001f1ff" for ch in cluster):
        return 2
    if cluster and ("\u1100" <= cluster[0] <= "\u11ff"
                    or "\ua960" <= cluster[0] <= "\ud7ff"):
        return 2  # one Hangul syllable
    return sum(_char_width(ch) for ch in cluster)


def _display_width(text):
    return sum(_cluster_width(c) for c in _clusters(text))


def _truncate(text, limit):
    """Truncate to a display width, cutting only between
    grapheme clusters. Stops scanning once the limit is
    exceeded, so a huge label costs O(limit), not O(len)."""
    out, width = [], 0
    clusters = _clusters(text)
    pending = next(clusters, None)
    while pending is not None:
        cluster = pending
        pending = next(clusters, None)
        cw = _cluster_width(cluster)
        if width + cw > limit:
            return "".join(out).rstrip("\u200d") + "\u2026"
        if width + cw > limit - 1 and pending is not None and \
                _cluster_width(pending) > 0:
            return "".join(out).rstrip("\u200d") + "\u2026"
        out.append(cluster)
        width += cw
    return text


def _truncate_tail(text, limit):
    """Truncate a path keeping its tail: hotspot paths share long
    directory prefixes and differ at the end, so head-truncation
    made distinct files look identical."""
    clusters = list(_clusters(text))
    if sum(_cluster_width(c) for c in clusters) <= limit:
        return text
    out, width = [], 0
    for cluster in reversed(clusters):
        cw = _cluster_width(cluster)
        if width + cw > limit - 1:
            break
        out.append(cluster)
        width += cw
    return "\u2026" + "".join(reversed(out)).lstrip("\u200d")


# Bidi overrides/isolates and BOM: valid XML, but they reorder the
# rendered poster text (an author named "Ada<U+202E>gnp" displays
# backwards) — a spoofing trick, not a name. ZWJ/ZWNJ stay: emoji
# sequences and Persian/Arabic names need them.
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069\ufeff]")


def _clean(text, limit=None):
    # Control characters (from a filename, author, or --title) are
    # invalid in XML 1.0 and would make the whole SVG unrenderable.
    # Lone surrogates (non-UTF-8 names kept distinct internally via
    # surrogateescape) render as the replacement character.
    text = re.sub(r"[\ud800-\udfff]", "�", str(text))
    text = _BIDI.sub("", text)
    # Invisible format characters (ZWSP, word joiner, bidi marks)
    # would make distinct labels look identical; ZWJ/ZWNJ stay.
    text = "".join(
        ch for ch in text
        if ch in "\u200c\u200d"
        or unicodedata.category(ch) != "Cf")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\ufffe\uffff]", " ",
                  text)
    if limit:
        text = _truncate(text, limit)
    return text


def _esc(text, limit=None):
    return html.escape(_clean(text, limit), quote=True)


def _est_em(text):
    """Rough rendered width in ems for the poster's font stack.
    Display-width truncation alone cannot keep a title of wide
    capitals ("W" is ~0.95em, not 0.55) or a long LINES value
    inside its panel; this estimate decides when to shrink."""
    total = 0.0
    for ch in text:
        if _char_width(ch) == 0:
            continue
        if unicodedata.east_asian_width(ch) in "WF":
            total += 1.0
        elif ch in "WM@":
            total += 0.98
        elif ch in "mw%":
            total += 0.88
        elif ch == "&":
            total += 0.72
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
    est = _est_em(plain) * (1.06 if weight == "bold" else 1.0)
    if max_width and est * size > max_width:
        # Shrink the font first: every SVG renderer honours
        # font-size, while some ignore textLength and would let
        # the text overflow. textLength remains only as the last
        # resort below the minimum readable size. Short labels
        # keep their natural size (and the demo poster is stable).
        size = max(9, int(max_width / max(est, 0.1)))
        if est * size > max_width:
            extra += (f' textLength="{max_width:.0f}" '
                      f'lengthAdjust="spacingAndGlyphs"')
    return (f'<text x="{_fmt(x)}" y="{_fmt(y)}" font-size="{size}" '
            f'fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}"{extra} '
            f'{FONT}>{html.escape(plain, quote=True)}</text>')


def _disambiguate(pairs):
    """pairs: [(full_label, display)] — when two distinct labels
    truncate to the same display text, suffix each with a short
    hash of the full label so they don't look like one entry
    counted twice."""
    def visual(text):
        return "".join(ch for ch in text
                       if ch not in "\u200c\u200d")
    displays = [visual(d) for _, d in pairs]
    out = []
    for full, display in pairs:
        if displays.count(visual(display)) > 1 \
                and full != display:
            digest = hashlib.sha1(
                full.encode("utf-8", "surrogateescape")
            ).hexdigest()[:4]
            display = f"{display}#{digest}"
        out.append(display)
    return out


def _bars(x, y, w, rows, color_offset=0):
    """Horizontal labelled bars. rows: [(label, value), ...]"""
    out = []
    if not rows:
        return [_text(x, y + 16, "no data", 15, MUTED)]
    displays = _disambiguate(
        [(label, _truncate(_clean(label.split("\x00")[0]), 34))
         for label, _ in rows])
    top = max(v for _, v in rows) or 1
    for i, ((label, value), display) in enumerate(
            zip(rows, displays)):
        ry = y + i * 34
        out.append(_text(x, ry + 15, display, 15,
                         max_width=w - 76))
        bw = max(4, (w - 90) * value / top)
        out.append(f'<rect x="{_fmt(x)}" y="{ry + 20}" '
                   f'width="{bw:.1f}" height="7" rx="3.5" '
                   f'fill="{ACCENTS[(i + color_offset) % len(ACCENTS)]}"/>')
        out.append(_text(x + w, ry + 15, f"{value:,}", 15, MUTED,
                         anchor="end", max_width=68))
    return out


def render_svg(title, stats, note=None):
    if not stats.get("total"):
        raise ValueError("cannot render a poster with no commits")
    label, buckets = stats["rhythm"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" '
        f'height="{H}" viewBox="0 0 {W} {H}" role="img">',
        f'<title>{_esc(title, 200)} — git history poster</title>',
        f'<desc>Git history poster for {_esc(title, 200)}: '
        f'{stats["total"]:,} '
        f'{"commit" if stats["total"] == 1 else "commits"} by '
        f'{stats.get("author_count", len(stats["authors"])):,} '
        f'{"author" if stats.get("author_count", 0) == 1 else "authors"}, '
        f'{stats["first"].isoformat()} to '
        f'{stats["last"].isoformat()} (author dates, UTC).</desc>',
        f'<clipPath id="poster-clip"><rect width="{W}" '
        f'height="{H}"/></clipPath>',
        f'<g clip-path="url(#poster-clip)">',
        f'<rect width="{W}" height="{H}" fill="{BG}"/>',
        f'<rect x="0" y="0" width="{W}" height="8" '
        f'fill="{ACCENTS[0]}"/>',
        _text(56, 78, title, 44, weight="bold", limit=44,
              max_width=W - 112),
        _text(56, 112,
              f"{stats['first'].isoformat()} → "
              f"{stats['last'].isoformat()}"
              f"   ·   painted by RepoFresco"
              + (f"   ·   {note}" if note else ""), 17, MUTED,
              max_width=W - 112),
    ]
    cards = [
        ("COMMITS", f"{stats['total']:,}"),
        ("AUTHORS",
         f"{stats.get('author_count', len(stats['authors'])):,}"),
        ("ACTIVE DAYS", f"{stats['active_days']:,}"),
        ("LONGEST STREAK", f"{stats['longest_streak']}d"),
        ("LINES", f"+{stats['added']:,} / −{stats['deleted']:,}"),
    ]
    cw = (W - 112 - 4 * 16) / 5
    for i, (k, v) in enumerate(cards):
        x = 56 + i * (cw + 16)
        parts.append(f'<rect x="{x:.0f}" y="136" width="{cw:.0f}" '
                     f'height="84" rx="12" fill="{PANEL}"/>')
        parts.append(_text(x + 18, 166, k, 12, MUTED,
                           spacing="1.5"))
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
    parts.append(f'<rect x="{px}" y="{py}" width="{pw}" '
                 f'height="{ph}" rx="12" fill="{PANEL}"/>')
    parts.append(_text(px + 22, py + 34, "RHYTHM", 12, MUTED,
                       spacing="1.5"))
    parts.append(_text(px + pw - 22, py + 34,
                       label + " (bucket start)", 13, MUTED,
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
                     f'width="{bw:.1f}" height="{max(bh, 2) if count else 0:.1f}" '
                     f'rx="2" fill="{color}" opacity="0.92">'
                     f'<title>{day.isoformat()}: {count}</title>'
                     f'</rect>')
    parts.append(_text(px + 22, base + 24,
                       buckets[0][0].isoformat(), 12, MUTED))
    if len(buckets) > 1:
        parts.append(_text(px + pw - 22, base + 24,
                           buckets[-1][0].isoformat(), 12, MUTED,
                           anchor="end"))
    parts.append(_text(px + 118, py + 34, f"peak {peak}", 13,
                       MUTED))

    # Authors + hotspots (right column)
    rx, rw = 740, 404
    parts.append(f'<rect x="{rx}" y="{py}" width="{rw}" '
                 f'height="{ph}" rx="12" fill="{PANEL}"/>')
    author_count = stats.get("author_count",
                             len(stats["authors"]))
    parts.append(_text(
        rx + 22, py + 34,
        "AUTHORS" if author_count <= 6
        else f"AUTHORS (top 6 of {author_count:,})",
        12, MUTED, spacing="1.5"))
    parts.extend(_bars(rx + 22, py + 46, rw - 44,
                       stats["authors"][:6]))

    hy = 522
    hotspot_count = stats.get("hotspot_count",
                              len(stats["hotspots"]))
    parts.append(_text(
        56, hy,
        "FILE HOTSPOTS" if hotspot_count <= 3
        else f"FILE HOTSPOTS (top 3 of {hotspot_count:,} files)",
        12, MUTED, spacing="1.5"))
    hot = stats["hotspots"][:3]
    displays = _disambiguate(
        [(p, _truncate_tail(_clean(p), 37)) for p, _ in hot])
    parts.append(_text(
        56, hy + 28,
        "   ·   ".join(f"{d} ({n})"
                       for d, (_, n) in zip(displays, hot))
        or "no files",
        16, max_width=W - 112))
    parts.append(_text(
        56, hy + 62,
        f"busiest day {stats['busiest_day'].isoformat()} "
        f"({stats['busiest_count']} "
        f"{'commit' if stats['busiest_count'] == 1 else 'commits'})"
        f"   ·   "
        f"earliest author date {stats['first'].isoformat()}"
        f"   ·   latest author date "
        f"{stats['last'].isoformat()} (UTC)", 15, MUTED,
        max_width=W - 112))
    parts.append("</g>")
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


# ----------------------------------------------------------------- cli

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # A typo'd flag should say what was probably meant, not
        # just dump usage at a first-time user.
        m = re.search(r"unrecognized arguments: (--[\w-]+)",
                      message)
        if m:
            known = [a for act in self._actions
                     for a in act.option_strings
                     if a.startswith("--")]
            close = difflib.get_close_matches(m.group(1), known,
                                              n=1)
            if close:
                message += f" (did you mean {close[0]}?)"
        m = re.search(r"argument (-o/--output|--output|--title): "
                      r"expected one argument", message)
        if m:
            flag = "--output" if "output" in m.group(1) \
                else "--title"
            message += (f" (a value starting with '-' needs the "
                        f"{flag}=VALUE form, e.g. {flag}=-foo)")
        super().error(message)


def _check_output(output, repo):
    """Refuse special files (FIFO/device) instead of blocking or
    silently discarding, refuse writing inside the repository's
    git directory (including bare/separate git dirs and hardlinks
    to its files), and warn on symlink-following and overwriting
    a tracked file. Returns warning strings."""
    warnings = []
    if output == "-":
        return warnings
    if output in ("/dev/stdout", "/dev/stderr") or \
            output.startswith("/dev/fd/"):
        raise RepoFrescoError(
            f"output {output} would mix the poster with the "
            f"status message — use '-o -' for stdout")
    if os.path.lexists(output) and not os.path.isfile(output):
        raise RepoFrescoError(
            f"output {output} exists and is not a regular file "
            f"(directory, FIFO, or device) — choose a regular "
            f"file path, or '-' for stdout (to discard the "
            f"poster: -o - >/dev/null)")
    # Resolve the actual git directory (bare, separate-git-dir,
    # and linked worktrees included); an ordinary directory that
    # merely happens to be named .git is fine.
    git_dirs = []
    if repo:
        for query in ("--absolute-git-dir", "--git-common-dir"):
            path = _git_ok(repo, "rev-parse", query)
            if path:
                if not os.path.isabs(path):
                    path = os.path.normpath(
                        os.path.join(os.path.abspath(repo), path))
                git_dirs.append(os.path.realpath(path))
    out_real = os.path.realpath(output)
    parts = out_real.split(os.sep)
    for i, part in enumerate(parts):
        if part.casefold() == ".git":
            candidate = os.sep.join(parts[:i + 1])
            if os.path.isfile(os.path.join(candidate, "HEAD")) \
                    and os.path.isfile(os.path.join(
                        candidate, "config")):
                raise RepoFrescoError(
                    f"output {output} is inside a .git "
                    f"directory; writing there could corrupt "
                    f"that repository")
    for git_dir in git_dirs:
        if out_real.casefold() == git_dir.casefold() or \
                out_real.casefold().startswith(
                    git_dir.casefold() + os.sep):
            raise RepoFrescoError(
                f"output {output} is inside the git directory "
                f"{git_dir}; writing there could corrupt the "
                f"repository — choose a path in the working tree")
        if os.path.exists(output):
            for name in ("config", "HEAD", "index",
                         "packed-refs"):
                target = os.path.join(git_dir, name)
                try:
                    if os.path.exists(target) and \
                            os.path.samefile(output, target):
                        raise RepoFrescoError(
                            f"output {output} is the same file "
                            f"as {target} (hardlink); writing "
                            f"there could corrupt the repository")
                except OSError:
                    pass
    if os.path.islink(output):
        warnings.append(
            f"output {output} is a symlink; writing through it "
            f"to {os.path.realpath(output)}")
    if repo:
        top = _git_ok(repo, "rev-parse", "--show-toplevel")
        if top:
            try:
                rel = os.path.relpath(os.path.abspath(output),
                                      os.path.realpath(top))
            except ValueError:
                rel = ".."  # different Windows drive
            if not rel.startswith("..") and _git_ok(
                    top, "ls-files", "--error-unmatch", "--",
                    f":(literal){rel}") is not None:
                warnings.append(
                    f"output {output} is tracked by git; it "
                    f"will be overwritten")
    return warnings


def _output_error(output, exc):
    """Plain-language write failure with the next step, based on
    the actual errno and the path as written (not normalized)."""
    import errno as errno_mod
    if isinstance(exc, IsADirectoryError) or \
            os.path.isdir(output):
        if output.endswith(("/", os.sep)) and \
                not os.path.isdir(output):
            return ("that path ends with a slash but is not an "
                    "existing directory — drop the trailing "
                    "slash or create the directory first")
        return ("that is a directory — give a file path, "
                "e.g. -o poster.svg")
    if exc.errno == errno_mod.ENOTDIR:
        return ("a component of that path is not a directory — "
                "check the path, e.g. -o poster.svg")
    if isinstance(exc, FileNotFoundError):
        parent = os.path.dirname(output)
        missing = parent
        while missing and not os.path.isdir(missing):
            up = os.path.dirname(missing)
            if up == missing:
                break
            missing = up if os.path.isdir(up) else missing
            if os.path.isdir(up):
                break
            missing = up
        # First missing component as written:
        parts = parent.split(os.sep)
        acc = os.sep if os.path.isabs(parent) else ""
        first_missing = parent
        for part in parts:
            if not part:
                continue
            acc = os.path.join(acc, part) if acc else part
            if not os.path.isdir(acc):
                first_missing = acc
                break
        return (f"the directory {first_missing} does not exist "
                f"— create it or choose another -o path")
    if isinstance(exc, PermissionError):
        return "permission denied — choose a writable -o path"
    return exc.strerror or str(exc)


def _dirty_config_warnings(repo):
    """Uncommitted .mailmap/.gitattributes (or info/attributes)
    can still influence numbers; say so instead of silently
    changing the poster. Checked by comparing blob hashes with
    --no-filters, never `git status` (which can run clean
    filters configured by the repository)."""
    warnings = []
    top = _git_ok(repo, "rev-parse", "--show-toplevel")
    if top:
        dirty = False
        pathspecs = [".mailmap", ".gitattributes",
                     ":(glob)**/.mailmap",
                     ":(glob)**/.gitattributes"]
        tracked = _git_ok(top, "ls-files", "-s", "-z", "--",
                          *pathspecs)
        if tracked:
            for entry in tracked.split("\x00"):
                if "\t" not in entry:
                    continue
                meta, path = entry.split("\t", 1)
                if os.path.basename(path).casefold() not in (
                        ".mailmap", ".gitattributes"):
                    continue
                head_blob = _git_ok(top, "rev-parse", "-q",
                                    "--verify", f"HEAD:{path}")
                current = _git_ok(
                    top, "hash-object", "--no-filters", "--",
                    path)
                if current != head_blob:
                    dirty = True
        untracked = _git_ok(top, "ls-files", "--others", "-z",
                            "--", *pathspecs)
        if untracked and any(
                os.path.basename(path).casefold() in (
                    ".mailmap", ".gitattributes")
                for path in untracked.split("\x00") if path):
            dirty = True
        if dirty:
            warnings.append(
                "uncommitted .mailmap/.gitattributes present; "
                "author names and binary/text detection may "
                "reflect the uncommitted versions")
    for query in ("--absolute-git-dir", "--git-common-dir"):
            path = _git_ok(repo, "rev-parse", query)
            if path:
                if not os.path.isabs(path):
                    path = os.path.normpath(
                        os.path.join(os.path.abspath(repo), path))
                git_dirs.append(os.path.realpath(path))
    out_real = os.path.realpath(output)
    parts = out_real.split(os.sep)
    for i, part in enumerate(parts):
        if part.casefold() == ".git":
            candidate = os.sep.join(parts[:i + 1])
            if os.path.isfile(os.path.join(candidate, "HEAD")) \
                    and os.path.isfile(os.path.join(
                        candidate, "config")):
                raise RepoFrescoError(
                    f"output {output} is inside a .git "
                    f"directory; writing there could corrupt "
                    f"that repository")
    for git_dir in git_dirs:
        if out_real.casefold() == git_dir.casefold() or \
                out_real.casefold().startswith(
                    git_dir.casefold() + os.sep):
            raise RepoFrescoError(
                f"output {output} is inside the git directory "
                f"{git_dir}; writing there could corrupt the "
                f"repository — choose a path in the working tree")
        if os.path.exists(output):
            for name in ("config", "HEAD", "index",
                         "packed-refs"):
                target = os.path.join(git_dir, name)
                try:
                    if os.path.exists(target) and \
                            os.path.samefile(output, target):
                        raise RepoFrescoError(
                            f"output {output} is the same file "
                            f"as {target} (hardlink); writing "
                            f"there could corrupt the repository")
                except OSError:
                    pass
    if os.path.islink(output):
        warnings.append(
            f"output {output} is a symlink; writing through it "
            f"to {os.path.realpath(output)}")
    if repo:
        top = _git_ok(repo, "rev-parse", "--show-toplevel")
        if top:
            try:
                rel = os.path.relpath(os.path.abspath(output),
                                      os.path.realpath(top))
            except ValueError:
                rel = ".."  # different Windows drive
            if not rel.startswith("..") and _git_ok(
                    top, "ls-files", "--error-unmatch", "--",
                    f":(literal){rel}") is not None:
                warnings.append(
                    f"output {output} is tracked by git; it "
                    f"will be overwritten")
    return warnings


def _output_error(output, exc):
    """Plain-language write failure with the next step, based on
    the actual errno and the path as written (not normalized)."""
    import errno as errno_mod
    if isinstance(exc, IsADirectoryError) or \
            os.path.isdir(output):
        if output.endswith(("/", os.sep)) and \
                not os.path.isdir(output):
            return ("that path ends with a slash but is not an "
                    "existing directory — drop the trailing "
                    "slash or create the directory first")
        return ("that is a directory — give a file path, "
                "e.g. -o poster.svg")
    if exc.errno == errno_mod.ENOTDIR:
        return ("a component of that path is not a directory — "
                "check the path, e.g. -o poster.svg")
    if isinstance(exc, FileNotFoundError):
        parent = os.path.dirname(output)
        missing = parent
        while missing and not os.path.isdir(missing):
            up = os.path.dirname(missing)
            if up == missing:
                break
            missing = up if os.path.isdir(up) else missing
            if os.path.isdir(up):
                break
            missing = up
        # First missing component as written:
        parts = parent.split(os.sep)
        acc = os.sep if os.path.isabs(parent) else ""
        first_missing = parent
        for part in parts:
            if not part:
                continue
            acc = os.path.join(acc, part) if acc else part
            if not os.path.isdir(acc):
                first_missing = acc
                break
        return (f"the directory {first_missing} does not exist "
                f"— create it or choose another -o path")
    if isinstance(exc, PermissionError):
        return "permission denied — choose a writable -o path"
    return exc.strerror or str(exc)


def _dirty_config_warnings(repo):
    """Uncommitted .mailmap/.gitattributes (or info/attributes)
    can still influence numbers; say so instead of silently
    changing the poster. Checked by comparing blob hashes with
    --no-filters, never `git status` (which can run clean
    filters configured by the repository)."""
    warnings = []
    top = _git_ok(repo, "rev-parse", "--show-toplevel")
    if top:
        dirty = False
        tracked = _git_ok(top, "ls-files", "-s", "-z")
        if tracked:
            for entry in tracked.split("\x00"):
                if "\t" not in entry:
                    continue
                meta, path = entry.split("\t", 1)
                if not path.endswith((".mailmap",
                                       ".gitattributes")):
                    continue
                blob = meta.split()[1] if len(
                    meta.split()) > 1 else ""
                current = _git_ok(
                    top, "hash-object", "--no-filters", "--",
                    path)
                if current is None or current != blob:
                    dirty = True
        untracked = _git_ok(top, "ls-files", "--others",
                            "--exclude-standard", "-z")
        if untracked and any(
                path.endswith((".mailmap", ".gitattributes"))
                for path in untracked.split("\x00")):
            dirty = True
        if dirty:
            warnings.append(
                "uncommitted .mailmap/.gitattributes present; "
                "author names and binary/text detection may "
                "reflect the uncommitted versions")
    for query in ("--absolute-git-dir", "--git-common-dir"):
        git_dir = _git_ok(repo, "rev-parse", query)
        if not git_dir:
            continue
        if not os.path.isabs(git_dir):
            git_dir = os.path.normpath(os.path.join(
                os.path.abspath(repo), git_dir))
        for rel, message in (
                (os.path.join("objects", "info", "alternates"),
                 "objects/info/alternates borrows another "
                 "object store; the poster depends on it"),
                (os.path.join("info", "attributes"),
                 ".git/info/attributes is non-empty and may "
                 "affect binary/text detection")):
            try:
                if os.path.getsize(os.path.join(
                        git_dir, rel)) > 0 and \
                        message not in warnings:
                    warnings.append(message)
            except OSError:
                pass
    return warnings


def _sanitize_terminal(text):
    """Git stderr is untrusted text; strip ANSI escapes and
    control characters before printing it to the terminal."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text)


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
                    help="output SVG path (default: "
                         "repofresco.svg; '-' for stdout)")
    ap.add_argument("--title", help="poster title (default: the "
                    "repository's name)")
    ap.add_argument("--demo", action="store_true",
                    help="render synthetic sample data instead of "
                         "a repo")
    ap.add_argument("--version", action="version",
                    version=f"repofresco {__version__}")
    args = ap.parse_args(argv)
    if args.demo and args.repo is not None:
        # Silently ignoring the repo would hand back a poster of
        # synthetic data that looks like the user's own project.
        ap.error("--demo renders synthetic sample data and takes "
                 "no REPO; drop one of them")
    if not args.output:
        ap.error("--output needs a path (or '-' for stdout)")
    if args.repo == "":
        ap.error("REPO must not be empty — omit it to use the "
                 "current directory, or pass a repository path")
    repo = args.repo or "."
    try:
        for warning in _check_output(
                args.output, "." if args.demo else repo):
            print(f"repofresco: warning: {warning}",
                  file=sys.stderr)
    except RepoFrescoError as exc:
        print(f"repofresco: error: {exc}", file=sys.stderr)
        return 2

    notes = []
    try:
        if args.demo:
            stats = compute_stats(demo_commits())
            title = (args.title or "").strip()
            if not _clean(title).strip():
                title = "demo-repository"
        else:
            def progress(n):
                if sys.stderr.isatty():
                    print(f"\rrepofresco: read {n:,} commits…",
                          end="", file=sys.stderr)
            stats = read_stats(repo, progress=progress)
            if sys.stderr.isatty() and stats["total"] >= 50000:
                print("\r" + " " * 40 + "\r", end="",
                      file=sys.stderr)
            title = (args.title or "").strip()
            if not _clean(title).strip():
                title = repo_title(repo)
            if is_shallow(repo):
                notes.append("shallow clone — history truncated")
                print("repofresco: warning: shallow clone; the "
                      "poster only covers the fetched history "
                      "and excludes the boundary commit's file "
                      "counts (`git fetch --unshallow` for the "
                      "full story)", file=sys.stderr)
            outside = other_ref_commits(repo)
            if outside:
                noun = "commit" if outside == 1 else "commits"
                notes.append(
                    f"HEAD history only — {outside:,} {noun} on "
                    f"other branches/tags/remotes not included")
                print(f"repofresco: warning: {outside:,} "
                      f"{noun} on other branches/tags/remotes "
                      f"are not reachable from HEAD and are not "
                      f"on the poster", file=sys.stderr)
            if stash_present(repo):
                notes.append("stash not included")
                print("repofresco: warning: a stash exists and "
                      "is not on the poster (HEAD history only)",
                      file=sys.stderr)
            for warning in _dirty_config_warnings(repo):
                notes.append(warning)
                print(f"repofresco: warning: {warning}",
                      file=sys.stderr)
            for warning in stats.get("git_warnings", [])[:3]:
                notes.append(_sanitize_terminal(warning)[:200])
                print("repofresco: "
                      + _sanitize_terminal(warning),
                      file=sys.stderr)
            today = datetime.datetime.now(
                datetime.timezone.utc).date()
            if stats["first"].year < 1970:
                notes.append("author dates include pre-1970 "
                             "outliers")
                print(f"repofresco: warning: earliest author "
                      f"date {stats['first'].isoformat()} is "
                      f"before 1970 (imported/crafted history?); "
                      f"rhythm buckets widen to fit it",
                      file=sys.stderr)
            if stats["last"] > today + datetime.timedelta(days=1):
                notes.append("author dates include the future")
                print(f"repofresco: warning: latest author "
                      f"date {stats['last'].isoformat()} is in "
                      f"the future (clock skew or crafted "
                      f"history?)", file=sys.stderr)
            if stats["binary_touches"] and (stats["added"]
                                            or stats["deleted"]):
                noun = "touch" if stats["binary_touches"] == 1 \
                    else "touches"
                notes.append(
                    f"{stats['binary_touches']:,} binary file "
                    f"{noun} count as hotspots with 0 lines")
                print(f"repofresco: warning: "
                      f"{stats['binary_touches']:,} binary file "
                      f"{noun} count as hotspots with 0 lines",
                      file=sys.stderr)
            if stats["binary_touches"] and not stats["added"] \
                    and not stats["deleted"]:
                notes.append("binary files count as hotspots "
                             "with 0 lines")
                print("repofresco: warning: only binary file "
                      "changes found; LINES shows +0 / \u22120 "
                      "because binary files have no line counts",
                      file=sys.stderr)
            if stats["non_utf8_labels"]:
                notes.append("some names are not valid UTF-8 "
                             "(shown as �)")
                print("repofresco: warning: some author/file "
                      "names are not valid UTF-8; they are "
                      "counted distinctly but shown with � on "
                      "the poster", file=sys.stderr)
    except RepoFrescoError as exc:
        print(f"repofresco: error: {exc}", file=sys.stderr)
        return 2

    svg = render_svg(title, stats,
                     note="; ".join(notes) or None)
    if args.output == "-":
        try:
            buffer = getattr(sys.stdout, "buffer", None)
            if buffer is not None:
                buffer.write(svg.encode("utf-8"))
                buffer.flush()
            else:
                sys.stdout.write(svg)
                sys.stdout.flush()
        except OSError as exc:
            print(f"repofresco: error: cannot write to stdout: "
                  f"{exc.strerror or exc}", file=sys.stderr)
            return 2
    else:
        try:
            # Atomic replace via a temp file in the target
            # directory (following a symlink to its target), so
            # a crash never leaves a half-written poster.
            # newline="\n": byte-identical on Windows too.
            target = os.path.realpath(args.output)
            parent = os.path.dirname(target) or "."
            fd, tmp_path = tempfile.mkstemp(
                dir=parent, prefix=".repofresco-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8",
                               newline="\n") as fh:
                    fh.write(svg)
                if os.path.exists(target):
                    os.chmod(tmp_path,
                             os.stat(target).st_mode & 0o777)
                os.replace(tmp_path, target)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as exc:
            why = _output_error(args.output, exc)
            print(f"repofresco: error: cannot write "
                  f"{args.output}: {why}", file=sys.stderr)
            return 2
        noun = "commit" if stats["total"] == 1 else "commits"
        print(f"wrote {args.output} "
              f"({stats['total']} {noun}, "
              f"{len(svg.encode())} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
