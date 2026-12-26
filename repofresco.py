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
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

# On `main` between releases this carries a .dev0 suffix so
# `--version` never claims unreleased code is the last release.
__version__ = "0.2.0.dev0"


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
    "diff.relative=false",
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
    "diff.context=3",
    "diff.interHunkContext=0",
    "extensions.worktreeConfig=false",
    # HEAD's committed .mailmap wins over a dirty worktree copy;
    # an extra mailmap.file from repo config is disabled.
    "mailmap.blob=HEAD:.mailmap",
    "mailmap.file=/dev/null",
    "core.attributesFile=/dev/null",
    "status.renames=false",
    "status.submoduleSummary=false",
    "status.aheadBehind=false",
    "status.branch=false",
    "status.showStash=false",
    "status.color=never",
    "diff.mnemonicPrefix=false",
    "core.untrackedCache=false",
    "core.bigFileThreshold=512m",
    "pack.windowMemory=256m",
    "pack.deltaCacheSize=256m",
    "core.deltaBaseCacheLimit=256m",
    "protocol.ext.allow=never",
    "status.ignoreSubmodules=none",
    "status.showUntrackedFiles=all",
    # Stat-cache shortcuts in repo config must not hide a
    # same-size/same-mtime edit from the dirty check.
    "core.checkStat=default",
    "core.trustctime=true",
    "index.skipHash=false",
    "diff.noprefix=false",
]


def _git_env():
    # Allowlist, not denylist: tokens and other secrets in the
    # caller's environment must not leak into git/filter
    # subprocesses. HOME/XDG stay so the user's own global git
    # config (trusted, as with any git command) still applies.
    keep = {"PATH", "HOME", "USERPROFILE", "HOMEDRIVE",
            "HOMEPATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP",
            "TMPDIR", "LANG", "TZ", "XDG_CONFIG_HOME",
            "LOCALAPPDATA", "APPDATA"}
    env = {k: v for k, v in os.environ.items()
           if k.upper() in keep}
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


_DEADLINE = [None]  # monotonic global deadline, set in main()
_QUERY_CACHE = {}  # (repo, args) -> result, CLI run only
_CACHE_ON = [False]


def _run_capped(cmd, cap, timeout, err_out=None):
    """Run a git query keeping at most `cap` bytes of stdout.

    capture_output would buffer unbounded output before any
    size check — a crafted repo (millions of refs, a huge
    status) could OOM the poster before the 4 MiB cap ever
    applied. Returns (returncode, stdout_bytes, huge);
    returncode is None on timeout/spawn failure. stdin is
    DEVNULL and stderr is discarded: aux queries never prompt
    and never inherit the terminal."""
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if err_out is not None
            else subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, env=_git_env())
    except OSError:
        return None, b"", False
    if err_out is not None:
        def drain_err():
            kept = 0
            try:
                while True:
                    chunk = proc.stderr.read1(65536) \
                        if hasattr(proc.stderr, "read1") \
                        else proc.stderr.read(65536)
                    if not chunk:
                        break
                    if kept < 65536:
                        err_out.append(chunk[:65536 - kept])
                        kept += len(err_out[-1])
            except (OSError, ValueError):
                pass
        threading.Thread(target=drain_err, daemon=True).start()
    chunks, total, huge = [], [0], [False]

    def drain():
        try:
            while True:
                chunk = proc.stdout.read1(65536) \
                    if hasattr(proc.stdout, "read1") \
                    else proc.stdout.read(65536)
                if not chunk:
                    break
                total[0] += len(chunk)
                if total[0] > cap:
                    huge[0] = True
                    proc.kill()
                    break
                chunks.append(chunk)
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(timeout=2)
        return None, b"", huge[0]
    reader.join(timeout=2)
    try:
        proc.stdout.close()
    except OSError:
        pass
    return proc.returncode, b"".join(chunks), huge[0]


def _query_timeout():
    timeout = 30
    if _DEADLINE[0] is not None:
        remaining = _DEADLINE[0] - time.monotonic()
        if remaining <= 0:
            return None
        timeout = min(timeout, remaining)
    return timeout


def _git_ok(repo, *args):
    """Run a read-only git query; return stripped stdout or None.

    Decoded with surrogateescape so non-UTF-8 paths/names stay
    distinct instead of collapsing into the same U+FFFD string."""
    key = (repo, args)
    if _CACHE_ON[0] and key in _QUERY_CACHE:
        return _QUERY_CACHE[key]
    timeout = _query_timeout()
    if timeout is None:
        return None
    rc, out, huge = _run_capped(_git_cmd(repo, *args),
                                4 * 1024 * 1024, timeout)
    if rc != 0 or huge:
        result = None
    else:
        result = out.decode("utf-8", "surrogateescape").strip()
    if _CACHE_ON[0]:
        _QUERY_CACHE[key] = result
    return result


def _git_query(repo, *args):
    """Like _git_ok but distinguishes failure modes for
    fail-closed scope checks. Returns (state, stdout) where
    state is "ok", "fail" (non-zero exit / timeout / no git),
    or "huge" (output over the 4 MiB cap — the query worked
    but the answer is too big to trust as a complete list)."""
    state, out, _rc = _git_query_rc(repo, *args)
    return state, out


def _git_query_rc(repo, *args):
    key = ("query", repo, args)
    if _CACHE_ON[0] and key in _QUERY_CACHE:
        return _QUERY_CACHE[key]
    timeout = _query_timeout()
    if timeout is None:
        return "fail", None, None
    rc, out, huge = _run_capped(_git_cmd(repo, *args),
                                4 * 1024 * 1024, timeout)
    if huge:
        result = ("huge", None, rc)
    elif rc != 0:
        result = ("fail", None, rc)
    else:
        result = ("ok",
                  out.decode("utf-8", "surrogateescape").strip(),
                  rc)
    if _CACHE_ON[0]:
        _QUERY_CACHE[key] = result
    return result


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
    if re.fullmatch(r"-?\d+", text):
        if len(text.lstrip("-").lstrip("0")) > 18:
            # 19+ digit timestamps: clamp, never drop.
            return datetime.date(1, 1, 1) \
                if text.startswith("-") \
                else datetime.date(9999, 12, 31)
        return _date_from_timestamp(int(text))
    m = re.match(r"(-?\d+)-(\d{1,2})-(\d{1,2})", text)
    if not m:
        return None
    if len(m.group(1).lstrip("-")) > 18:
        # int() on a crafted mega-year hits Python's digit
        # limit and crashes; clamp by sign instead.
        year = 1 if m.group(1).startswith("-") else 9999
        return datetime.date(year, 1, 1)
    year = min(9999, max(1, int(m.group(1))))
    month = min(12, max(1, int(m.group(2))))
    day = min(31, max(1, int(m.group(3))))
    while True:
        try:
            return datetime.date(year, month, day)
        except ValueError:  # e.g. Feb 30 in a crafted history
            day -= 1


def _date_was_clamped(text):
    """True when _parse_date had to clamp an out-of-range date
    into 0001..9999, so the poster can label it instead of
    presenting 9999-12-31 as a real author date."""
    text = text.strip()
    if re.fullmatch(r"-?\d+", text):
        if len(text.lstrip("-").lstrip("0")) > 18:
            return True
        days = int(text) // 86400
        ordinal = _EPOCH.toordinal() + days
        return not (datetime.date.min.toordinal() <= ordinal
                    <= datetime.date.max.toordinal())
    m = re.match(r"(-?\d+)-(\d{1,2})-(\d{1,2})", text)
    if not m:
        return False
    if len(m.group(1).lstrip("-")) > 18:
        return True
    year, month, day = (int(m.group(1)), int(m.group(2)),
                        int(m.group(3)))
    if not (1 <= year <= 9999 and 1 <= month <= 12
            and 1 <= day <= 31):
        return True
    try:
        datetime.date(year, month, day)
        return False
    except ValueError:
        return True


def _parse_tokens(tokens):
    """Yield commit dicts from an iterable of NUL-separated tokens
    in `git log -z --numstat` format (see parse_log). Streaming:
    tokens are consumed lazily so a huge history is aggregated,
    never held whole in memory."""
    it = iter(tokens)
    pending = []

    def next_token():
        if pending:
            return pending.pop(0)
        return next(it, None)

    def entry_like(token):
        return token is None or token == "" or \
            token.startswith("\n") or token.startswith(":") or \
            re.match(r"(-|\d+)\t(-|\d+)\t", token) is not None

    while True:
        sha = next_token()
        if sha is None:
            return
        sha = sha.strip()
        if not sha:
            continue
        # A crafted author name containing NUL splits into
        # extra tokens and would shift email/date, dropping
        # the commit. Resync on the timestamp token that is
        # followed by a diff entry (or the empty terminator):
        # everything before the email is the author name.
        header = [next_token(), next_token(), next_token()]
        if any(token is None for token in header):
            return
        peek = next_token()
        if re.fullmatch(r"-?\d+", header[2].strip()) and \
                entry_like(peek):
            author, email, date_s = header
            if peek is not None:
                pending.append(peek)
        else:
            buffer = header + ([peek] if peek is not None
                               else [])
            author = email = date_s = None
            while len(buffer) < 18:
                if len(buffer) >= 4 and re.fullmatch(
                        r"-?\d+", buffer[-2].strip()) and \
                        entry_like(buffer[-1]):
                    author = "\x00".join(buffer[:-3])
                    email, date_s = buffer[-3], buffer[-2]
                    pending.append(buffer[-1])
                    break
                token = next_token()
                if token is None:
                    break
                buffer.append(token)
            if author is None:
                if len(buffer) < 3:
                    return
                author, email, date_s = buffer[:3]
                pending.extend(buffer[3:])
        date = _parse_date(date_s)
        files, renames, added, deleted, binary = [], [], 0, 0, 0
        gitlinks = set()
        added_files, deleted_files, copies = [], [], []
        files_truncated = False
        files_bytes = [0]
        # added/deleted/rename/copy/gitlink lists share one
        # byte budget: a count cap alone lets 200,000 paths
        # of 64 KiB each hold ~120 MB for one commit.
        aux_bytes = [0]

        def aux_append(lst, item, size):
            nonlocal files_truncated
            if len(lst) < 200000 and \
                    aux_bytes[0] + size <= 8 * 1024 * 1024:
                lst.append(item)
                aux_bytes[0] += size
            else:
                files_truncated = True
        first_entry = True
        while True:
            entry = next_token()
            if entry is None or entry == "":
                break
            if first_entry and entry.startswith("\n"):
                entry = entry[1:]
            first_entry = False
            if entry.startswith(":"):
                # --raw entry: modes tell gitlinks (160000) apart
                # from files; numstat alone counts a submodule
                # pointer bump as 1 added / 1 deleted line.
                fields = entry[1:].split()
                status = fields[-1] if fields else ""
                modes = fields[:2]
                raw_path = next_token()
                if status[:1] in ("R", "C"):
                    # Two paths follow: old, then new. Lineage
                    # needs both; a copy is not a rename (the
                    # source keeps its own history).
                    raw_new = next_token()
                    if raw_path and raw_new:
                        if status[:1] == "C":
                            aux_append(
                                copies, (raw_path, raw_new),
                                len(raw_path) + len(raw_new))
                    raw_path = raw_new
                elif raw_path and status:
                    if status[:1] == "A":
                        aux_append(added_files, raw_path,
                                   len(raw_path))
                    elif status[:1] == "D":
                        aux_append(deleted_files, raw_path,
                                   len(raw_path))
                if raw_path and "160000" in modes and \
                        not (len(modes) == 2
                             and modes.count("160000") == 1
                             and "000000" not in modes):
                    # Pure gitlink add/remove/pointer bump: 0
                    # lines. A gitlink<->file typechange counts
                    # the file side's lines instead of
                    # swallowing them.
                    if raw_path not in gitlinks:
                        if aux_bytes[0] + len(raw_path) <= \
                                8 * 1024 * 1024:
                            gitlinks.add(raw_path)
                            aux_bytes[0] += len(raw_path)
                        else:
                            files_truncated = True
                continue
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
                if old and new and (old, new) not in copies:
                    aux_append(renames, (old, new),
                               len(old) + len(new))
            # Real git counts fit easily; the length guard keeps a
            # crafted stream from building a giant int.
            if path in gitlinks:
                pass  # submodule pointer: hotspot, 0 lines
            elif a == "-" and d == "-":
                binary += 1
            else:
                if a.isdigit() and len(a) <= 15:
                    added += int(a)
                if d.isdigit() and len(d) <= 15:
                    deleted += int(d)
            if path:
                if len(files) < 200000 and \
                        files_bytes[0] + len(path) <= \
                        8 * 1024 * 1024:
                    files.append(path)
                    files_bytes[0] += len(path)
                else:
                    files_truncated = True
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
            "copies": copies,
            "added_files": added_files,
            "deleted_files": deleted_files,
            "date_clamped": _date_was_clamped(date_s),
            "files_truncated": files_truncated,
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
    present truncated history as the whole story. None when
    the query fails — unknown must not read as "complete"."""
    state, out = _git_query(repo, "rev-parse",
                            "--is-shallow-repository")
    if state != "ok":
        return None
    return out == "true"


def shallow_shas(repo):
    """Boundary commits of a shallow clone. git diffs them against
    the empty tree, so their numstat counts the whole tree as
    added; the poster excludes their file/line counts (the commit
    itself still counts) instead of inflating LINES. None when
    the boundary list cannot be read (fail-closed: the caller
    labels the poster instead of trusting the counts)."""
    state, path = _git_query(repo, "rev-parse", "--git-path",
                             "shallow")
    if state != "ok" or not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(repo, path)
    if not os.path.exists(path):
        return frozenset()
    try:
        fd = os.open(path, os.O_RDONLY
                     | getattr(os, "O_NONBLOCK", 0))
        try:
            import stat as stat_mod
            info = os.fstat(fd)
            if not stat_mod.S_ISREG(info.st_mode) or \
                    info.st_size > 4 * 1024 * 1024:
                return None
            data = os.read(fd, 4 * 1024 * 1024)
        finally:
            os.close(fd)
        text = data.decode("utf-8", "surrogateescape")
        return frozenset(line.strip()
                         for line in text.splitlines()
                         if line.strip())
    except OSError:
        return None


# Ref namespaces that never hold history the poster should warn
# about: the stash is reported separately, replace refs are
# ignored by design, notes point at note trees (not history),
# (bisect/custom refs do hold history and are counted).
_NON_HISTORY_REF_PREFIXES = ("refs/replace/", "refs/notes/")


def other_ref_commits(repo):
    """Commits on branches/tags/remotes, other worktrees' HEADs,
    and custom refs (refs/pull/*, refs/original/*, ...) that
    HEAD cannot reach. The poster paints HEAD's history;
    unmerged work must be labelled, not silently omitted.
    Returns None when the check itself fails — a failed query
    must never read as "nothing outside HEAD" (fail-closed)."""
    state, listing = _git_query(repo, "worktree", "list",
                                "--porcelain", "-z")
    if state != "ok":
        return None
    heads = []
    for field in listing.split("\x00"):
        if field.startswith("HEAD "):
            sha = field[5:].strip()
            if sha and set(sha) != {"0"} and \
                    re.fullmatch(r"[0-9a-f]{40,64}", sha):
                heads.append(sha)
    # Enumerate custom refs explicitly: --branches/--tags/
    # --remotes silently skip refs/pull/* and any other
    # namespace a forge or tool invented.
    state, refs = _git_query(
        repo, "for-each-ref",
        "--format=%(refname)%00%(objecttype)%00%(*objecttype)"
        "%00%(objectname)%00%(*objectname)")
    if state != "ok":
        return None
    tips = list(heads)
    for line in refs.splitlines():
        fields = line.split("\x00")
        if len(fields) != 5:
            continue
        refname, objtype, peeled_type, oid, peeled = fields
        if refname.startswith(("refs/heads/", "refs/tags/",
                               "refs/remotes/")):
            continue  # covered by the rev-list flags below
        if refname == "refs/stash" or \
                refname == (_notes_ref(repo) or "") or \
                refname.startswith(_NON_HISTORY_REF_PREFIXES):
            continue
        # Only refs that peel to a commit can hold history; a
        # ref to a blob/tree is data, not unmerged work.
        if peeled_type == "commit" and peeled:
            tips.append(peeled)
        elif objtype == "commit" and oid:
            tips.append(oid.lower())
    # Pseudo-refs (FETCH_HEAD and friends) can hold commits no
    # real ref reaches; enumerate them in every worktree's
    # git dir, not just the current one — a linked worktree's
    # MERGE_HEAD is invisible from the main worktree. Files
    # are read directly (rev-parse only resolves the current
    # worktree's pseudo-refs); a present file with no valid
    # OID is corrupt: fail closed.
    git_dirs = []
    for query in ("--absolute-git-dir", "--git-common-dir"):
        path = _git_ok(repo, "rev-parse", query)
        if path:
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(
                    os.path.abspath(repo), path))
            git_dirs.append(path)
    if git_dirs:
        worktrees_dir = os.path.join(git_dirs[-1], "worktrees")
        try:
            for name in sorted(os.listdir(worktrees_dir)):
                candidate = os.path.join(worktrees_dir, name)
                if os.path.isdir(candidate):
                    git_dirs.append(candidate)
        except OSError:
            pass
    git_dirs = list(dict.fromkeys(
        os.path.realpath(path) for path in git_dirs))
    import stat as stat_mod
    for name in ("FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD",
                 "CHERRY_PICK_HEAD", "REVERT_HEAD",
                 "REBASE_HEAD", "BISECT_HEAD",
                 "BISECT_EXPECTED_REV", "MERGE_AUTOSTASH",
                 "AUTO_MERGE"):
        for git_dir in git_dirs:
            path = os.path.join(git_dir, name)
            if not os.path.lexists(path):
                continue
            try:
                fd = os.open(path, os.O_RDONLY
                             | getattr(os, "O_NONBLOCK", 0))
                try:
                    info = os.fstat(fd)
                    if not stat_mod.S_ISREG(info.st_mode) or \
                            info.st_size > 1024 * 1024:
                        return None
                    raw = os.read(fd, 1024 * 1024)
                finally:
                    os.close(fd)
            except OSError:
                return None
            oids = []
            for line in raw.decode("utf-8", "replace") \
                    .splitlines():
                oid = line.split()[0] if line.split() else ""
                if re.fullmatch(r"[0-9a-fA-F]{40,64}", oid):
                    oids.append(oid.lower())
            if not oids:
                return None  # corrupt pseudo-ref
            if name != "AUTO_MERGE":
                # AUTO_MERGE holds a tree; MERGE_HEAD covers
                # the commit. Others are commit tips.
                tips.extend(oids)
    tips = list(dict.fromkeys(tips))
    if len(tips) > 5000:
        return None  # argv bound: fail closed, not E2BIG
    out = _git_ok(repo, "rev-list", "--count", "--branches",
                  "--tags", "--remotes", *tips, "--not", "HEAD")
    if out is None and tips:
        # A stale/invalid worktree HEAD or custom-ref tip must
        # not silence the warning; retry with the standard
        # namespaces, and if that works the count is a floor.
        # Mark it unknown only if even that fails.
        out = _git_ok(repo, "rev-list", "--count", "--branches",
                      "--tags", "--remotes", "--not", "HEAD")
        if out is not None:
            try:
                # Floor count plus an unknown remainder: report
                # unknown unless the floor already proves some
                # commits are outside (then the exact number is
                # still not known, so stay fail-closed).
                return None
            except ValueError:
                return None
    try:
        return int(out) if out is not None else None
    except ValueError:
        return None


def stash_present(repo):
    """True when a stash holds work HEAD cannot reach; False
    when there is no stash or its commits are already in HEAD
    (a stash ref manually pointed at HEAD is not hidden work);
    None when the check fails. Its internal parent commits make
    a commit count misleading, so it is present/absent only."""
    state, _ = _git_query(repo, "rev-parse", "--verify", "-q",
                          "refs/stash^{commit}")
    if state != "ok":
        # Distinguish "no stash" from a corrupt stash ref
        # (garbage oid, non-commit): the latter is unknown,
        # never a clean "no stash".
        state2, out2 = _git_query(
            repo, "for-each-ref", "--format=%(refname)",
            "refs/stash")
        if state2 != "ok":
            return None
        if out2 and "refs/stash" in out2.splitlines():
            return None
        git_dir = _git_ok(repo, "rev-parse",
                          "--absolute-git-dir")
        if git_dir and os.path.exists(
                os.path.join(git_dir, "refs", "stash")):
            return None
        state3, _ = _git_query(repo, "rev-parse", "--git-dir")
        return False if state3 == "ok" else None
    state, out = _git_query(repo, "rev-list", "--count",
                            "refs/stash", "--not", "HEAD")
    if state != "ok":
        return None
    try:
        return int(out) > 0
    except (TypeError, ValueError):
        return None


def root_commit_count(repo):
    """Number of root commits in HEAD's history, or None when
    the query fails. Multiple roots (merged orphan histories)
    are legitimate but worth labelling. In a shallow clone
    the boundary commits look like roots; they are excluded,
    or every shallow merge would read as orphan histories."""
    state, out = _git_query(repo, "rev-list",
                            "--max-parents=0", "HEAD")
    if state != "ok":
        return None
    roots = [line.strip() for line in (out or "").splitlines()
             if line.strip()]
    if is_shallow(repo):
        boundary = shallow_shas(repo)
        if boundary is None:
            return None
        roots = [sha for sha in roots if sha not in boundary]
        # The true root may be beyond the boundary; report
        # at most the visible non-boundary roots, and never
        # claim orphan histories from truncation alone.
        return len(roots) if roots else 1
    return len(roots)



def _worktree_guess(repo):
    """Nearest ancestor (including `repo`) holding a `.git`
    entry, or None. Repo config can hide the real worktree
    (`core.bare=true` in a normal checkout makes
    `--show-toplevel` fail and the dirty check read clean), so
    several checks need the on-disk layout as a fallback.
    Passing the `.git` directory itself guesses its parent."""
    try:
        cur = os.path.abspath(repo)
    except (OSError, ValueError):
        return None
    if os.path.basename(cur) == ".git" and \
            os.path.isdir(cur):
        return os.path.dirname(cur)
    while True:
        if os.path.lexists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _head_mailmap(repo):
    """The mailmap blob spec to pin (`HEAD:.mailmap`, or the
    target of a committed symlink `.mailmap`), or None when
    HEAD commits no usable mailmap. Otherwise the log pass
    must not consult any mailmap at all: git otherwise falls
    back to an uncommitted (even ignored) worktree `.mailmap`
    and silently renames authors — and a FIFO there hangs
    the run. `%aN` always applies mailmap, so the no-mailmap
    pass uses `%an` plus `log.mailmap=false`. A committed
    symlink `.mailmap` -> docs/mailmap otherwise reads as
    the link-target text and silently does nothing."""
    state, out = _git_query(
        repo, "ls-tree", "-z", "HEAD", "--", ".mailmap")
    if state != "ok" or not out:
        return None
    meta = out.split("\t", 1)[0].split()
    if len(meta) < 3:
        return None
    mode, _kind, oid = meta[0], meta[1], meta[2]
    if mode in ("100644", "100755"):
        return "HEAD:.mailmap"
    if mode != "120000":
        return None
    state, target = _git_query(repo, "cat-file", "-p", oid)
    if state != "ok" or not target:
        return None
    target = target.strip()
    # Resolve inside the tree only.
    parts = []
    for part in target.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        return None
    resolved = "/".join(parts)
    state, out = _git_query(repo, "cat-file", "-t",
                            f"HEAD:{resolved}")
    return f"HEAD:{resolved}" if state == "ok" and \
        out == "blob" else None


def _check_special_files(repo):
    """Refuse FIFO/device `.mailmap`/`.gitattributes`/
    `.gitignore`/`.gitmodules` before git opens them: git
    reads these during log/status and a FIFO blocks until the
    180-second deadline instead of erroring. Root files are
    read even when ignored; nested attributes/ignore files
    are checked when tracked or untracked-but-not-ignored
    (the ones status actually consults)."""
    import stat as stat_mod
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
    if not top:
        return
    candidates = [os.path.join(top, name) for name in
                  (".mailmap", ".gitattributes", ".gitignore",
                   ".gitmodules")]
    git_entry = os.path.join(top, ".git")
    if os.path.isdir(git_entry):
        candidates += [os.path.join(git_entry, "config"),
                       os.path.join(git_entry, "HEAD")]
    state, excludes = _git_query(
        repo, "config", "--local", "--get",
        "core.excludesFile")
    if state == "ok" and excludes:
        candidates.append(os.path.expanduser(excludes))
    state, listing = _git_query(
        top, "ls-files", "-z", "--cached", "--others",
        "--exclude-standard", "--",
        ":(glob)**/.gitattributes", ":(glob)**/.gitignore")
    if state == "ok" and listing:
        for rel in listing.split("\x00"):
            if rel:
                candidates.append(os.path.join(top, rel))
    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        try:
            mode = os.stat(path).st_mode
        except OSError:
            continue  # absent or dangling symlink: git copes
        if not stat_mod.S_ISREG(mode):
            raise RepoFrescoError(
                f"{path} is not a regular file (FIFO or "
                f"device); git would block reading it — "
                f"replace it with a regular file and retry")


def _read_regular_capped(path, cap=1048576):
    """Bytes of a regular file, or None when absent/non-
    regular/unreadable. O_NONBLOCK + fstat first: opening a
    FIFO with plain open() blocks until a writer appears."""
    import stat as stat_mod
    try:
        fd = os.open(path, os.O_RDONLY
                     | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat_mod.S_ISREG(info.st_mode):
            return None
        return os.read(fd, cap)
    except OSError:
        return None
    finally:
        os.close(fd)


def _preflight_special_files(repo):
    """Filesystem-only FIFO/device check, run before any git
    invocation: git itself blocks opening a FIFO `.git/index`,
    `config`, `HEAD`, `packed-refs`, `shallow`, info files, or
    an `include.path` target, so checking after the first git
    query is too late. Covers the worktree root files, the
    git dir (bare/separate/linked included), the common dir,
    and per-worktree git dirs."""
    import stat as stat_mod
    candidates = []

    def add(path):
        if path and path not in candidates:
            candidates.append(path)

    def add_git_dir(git_dir):
        if not git_dir or not os.path.isdir(git_dir):
            return
        for name in ("config", "config.worktree", "HEAD",
                     "index", "packed-refs", "shallow",
                     "commondir", "gitdir",
                     os.path.join("info", "attributes"),
                     os.path.join("info", "exclude"),
                     os.path.join("objects", "info",
                                  "alternates")):
            add(os.path.join(git_dir, name))
        # Common dir (linked worktrees share config/refs).
        common = git_dir
        try:
            raw = _read_regular_capped(
                os.path.join(git_dir, "commondir"), 4096)
            rel = raw.decode("utf-8", "ignore").strip() \
                if raw else ""
            if rel:
                common = rel if os.path.isabs(rel) else \
                    os.path.normpath(os.path.join(git_dir, rel))
        except OSError:
            pass
        if os.path.realpath(common) != os.path.realpath(git_dir):
            add_git_dir(common)
        worktrees = os.path.join(common, "worktrees")
        try:
            for name in sorted(os.listdir(worktrees)):
                sub = os.path.join(worktrees, name)
                if os.path.isdir(sub) and \
                        os.path.realpath(sub) != \
                        os.path.realpath(git_dir):
                    for fname in ("HEAD", "index", "config",
                                  "config.worktree", "locked",
                                  "gitdir", "commondir"):
                        add(os.path.join(sub, fname))
        except OSError:
            pass
        # include.path targets named by this config.
        config = os.path.join(git_dir, "config")
        raw = _read_regular_capped(config, 262144)
        text = raw.decode("utf-8", "ignore") if raw else ""
        for match in re.finditer(
                r"(?im)^\s*path\s*=\s*(\S.*?)\s*$", text):
            target = os.path.expanduser(
                match.group(1).strip("\"'"))
            if not os.path.isabs(target):
                target = os.path.normpath(
                    os.path.join(git_dir, target))
            add(target)

    guess = _worktree_guess(repo)
    if guess:
        for name in (".mailmap", ".gitattributes",
                     ".gitignore", ".gitmodules"):
            add(os.path.join(guess, name))
        entry = os.path.join(guess, ".git")
        if os.path.isdir(entry):
            add_git_dir(entry)
        elif os.path.isfile(entry):
            try:
                raw = _read_regular_capped(entry, 4096)
                first = raw.decode(
                    "utf-8", "ignore").strip() if raw else ""
                if first.startswith("gitdir:"):
                    target = first[len("gitdir:"):].strip()
                    if not os.path.isabs(target):
                        target = os.path.normpath(
                            os.path.join(guess, target))
                    add_git_dir(target)
            except OSError:
                pass
    # Bare repo or the git dir itself was passed.
    if os.path.isdir(repo) and (
            os.path.isfile(os.path.join(repo, "HEAD")) or
            os.path.lexists(os.path.join(repo, "config"))):
        add_git_dir(os.path.abspath(repo))
    # Nested attribute/ignore FIFOs: git's own ls-files
    # --ignored does not list non-regular files, so scan the
    # tree directly (bounded; .git excluded).
    if guess:
        seen = 0
        for dirpath, dirnames, filenames in os.walk(guess):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            seen += len(dirnames) + len(filenames)
            if seen > 20000:
                break
            for name in filenames:
                if name in (".gitattributes", ".gitignore"):
                    add(os.path.join(dirpath, name))
    for path in candidates:
        try:
            mode = os.stat(path).st_mode
        except OSError:
            continue  # absent/dangling: git copes
        if not stat_mod.S_ISREG(mode):
            raise RepoFrescoError(
                f"{path} is not a regular file (FIFO or "
                f"device); git would block reading it — "
                f"replace it with a regular file and retry")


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
    # An empty/bogus `.git` entry inside it does not make it
    # initialized (git ignores it and still finds the parent),
    # and `core.bare=true` can hide the parent top entirely, so
    # fall back to the on-disk layout. `-z` keeps tab/newline
    # submodule paths raw instead of C-quoted.
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
    if top:
        try:
            rel = os.path.relpath(os.path.realpath(repo),
                                  os.path.realpath(top))
        except ValueError:
            rel = ".."  # different Windows drive: not inside
        if rel not in (".", "") and rel != ".." and \
                not rel.startswith(".." + os.sep):
            rel_git = rel.replace(os.sep, "/")
            # The argument may sit *inside* a deinitialized
            # submodule, so check every ancestor prefix too.
            parts = rel_git.split("/")
            prefixes = ["/".join(parts[:i + 1])
                        for i in range(len(parts))]
            stage = _git_ok(
                top, "ls-files", "-s", "-z", "--",
                *[f":(literal){prefix}" for prefix in prefixes])
            if stage and any(
                    rec.startswith("160000 ") and
                    rec.split("\t", 1)[-1] in prefixes
                    for rec in stage.split("\x00") if rec):
                raise RepoFrescoError(
                    f"{repo} is a submodule that is not "
                    f"initialized — run `git -C "
                    f"{shlex.quote(top)} submodule update "
                    f"--init -- {shlex.quote(rel_git)}` first, "
                    f"or pass the parent repository to paint "
                    f"that instead")


_TOKEN_CAP = 64 * 1024  # bytes kept per token; see _token_reader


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
                        + overflow.hexdigest()[:16].encode()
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
                    + overflow.hexdigest()[:16].encode()
            out_queue.put(token.decode("utf-8", "surrogateescape"))
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _diff_driver_pins(repo):
    """Pin every configured diff driver's binary flag off, so a
    repo config `diff.<driver>.binary=true` plus a .gitattributes
    `diff=<driver>` cannot silently zero the line counts."""
    # Local scope only: a diff driver in the user's trusted
    # global config is their own choice, like any git command.
    state, out, rc = _git_query_rc(
        repo, "config", "--local", "--get-regexp",
        r"^diff\..*\.binary$")
    if state == "huge":
        return None  # too many drivers to pin: caller warns
    if state == "fail" and rc != 1:
        return None  # query failed (rc 1 = no drivers: fine)
    pins = []
    if state == "ok" and out:
        for line in out.splitlines():
            key = line.split()[0] if line.split() else ""
            if key.startswith("diff.") and \
                    key.endswith(".binary"):
                if not re.fullmatch(
                        r"diff\.[^\s=]+\.binary", key):
                    # A driver name with '=' or other magic
                    # would misparse as a pin; fail closed.
                    return None
                pins.append(f"{key}=false")
    if len(pins) > 200 or \
            sum(len(pin) for pin in pins) > 32768:
        # Pinning huge driver lists would blow the argv limit
        # and traceback; warn instead (caller).
        return None
    return pins


def _filter_driver_pins(repo):
    """Pin repo-local filter drivers' clean/smudge/process
    commands to `cat`. `git status` may hash a same-size
    modified file through its clean filter — repo config must
    never turn a read-only poster run into command execution.
    Drivers defined only in the user's trusted global/system
    config are not pinned: pinning them made a clean tree
    read dirty (the index blob is the filtered form).
    None when too many/invalid drivers to pin safely."""
    state, out, rc = _git_query_rc(
        repo, "config", "--local", "--get-regexp",
        r"^filter\..*\.(clean|smudge|process)$")
    if state == "huge":
        return None
    if state == "fail" and rc != 1:
        return None
    pins = []
    if state == "ok" and out:
        for line in out.splitlines():
            key = line.split()[0] if line.split() else ""
            if not re.fullmatch(
                    r"filter\.[^\s=]+\."
                    r"(clean|smudge|process)", key):
                return None
            pins.append(f"{key}=cat")
    if len(pins) > 200 or \
            sum(len(pin) for pin in pins) > 32768:
        return None
    return pins


def _status_query(repo):
    """`git status --porcelain -z --untracked-files=all` with
    filter drivers pinned off. Returns (state, stdout) like
    _git_query; state "fail" when drivers cannot be pinned."""
    pins = _filter_driver_pins(repo)
    if pins is None:
        return "fail", None
    cmd = _git_cmd(repo, "status", "--porcelain", "-z",
                   "--untracked-files=all",
                   "--ignore-submodules=dirty")
    if _git_ok(repo, "rev-parse",
               "--is-bare-repository") == "true":
        # `core.bare=true` in a normal checkout hides the
        # worktree from status (dirty reads clean). When the
        # on-disk layout still shows a worktree, name it
        # explicitly; a true bare repo has no guess and
        # status simply fails as before (callers treat bare
        # as no-worktree, never as verified clean).
        guess = _worktree_guess(repo)
        if guess:
            cmd[cmd.index("-C") + 2:cmd.index("-C") + 2] = \
                ["--work-tree=" + guess]
    for pin in pins:
        cmd[2:2] = ["-c", pin]
    timeout = _query_timeout()
    if timeout is None:
        return "fail", None
    rc, out, huge = _run_capped(cmd, 4 * 1024 * 1024, timeout)
    if huge:
        return "huge", None
    if rc != 0:
        return "fail", None
    # No strip(): porcelain entries start with a status column
    # that may be a space (" M path"); stripping shifts paths.
    return "ok", out.decode("utf-8", "surrogateescape")


def _log_command(repo, pins=None, mailmap=True):
    # %aN/%aE respect HEAD's committed .mailmap, so a renamed
    # author is not counted as two people on their own poster;
    # the email distinguishes same-named different people. When
    # HEAD has no .mailmap blob, %an/%ae plus log.mailmap=false
    # keep an uncommitted/ignored worktree .mailmap from
    # silently renaming authors (see _head_mailmap). %at:
    # author timestamp, bucketed by UTC date. No --cc here:
    # `--cc --numstat` is a first-parent diff, so a clean merge
    # would double-count the branch it merged. Evil-merge extras
    # come from the combined-diff pass below. --no-ext-diff /
    # --no-textconv: repo config/attributes must not run
    # commands. --find-renames with diff.renames=true pinned:
    # rename detection on, copy detection off (a copy's source
    # keeps its own hotspot history).
    name_fmt = ["%H", "%aN", "%aE", "%at"] if mailmap \
        else ["%H", "%an", "%ae", "%at"]
    fmt = "%x00".join(name_fmt) + "%x00"
    cmd = _git_cmd(repo, "log", "--raw", "--numstat", "-z",
                   "--no-color",
                    "--no-diff-merges", "--topo-order",
                    "--no-ext-diff", "--no-textconv", "--no-relative",
                    "--find-renames=50%",
                    f"--pretty=format:{fmt}")
    if pins is None:
        pins = _diff_driver_pins(repo) or []
    for pin in pins:
        cmd[2:2] = ["-c", pin]
    # Insert after the standard pins (last -c wins), so a
    # symlink-resolved mailmap target overrides the default
    # HEAD:.mailmap pin.
    at = cmd.index("log")
    if not mailmap:
        cmd[at:at] = ["-c", "log.mailmap=false"]
    elif isinstance(mailmap, str):
        cmd[at:at] = ["-c", f"mailmap.blob={mailmap}"]
    return cmd


def _segment_reader(stream, out_queue):
    """Split a byte stream into (text, delimiter) segments on
    NUL and newline, capping each segment at 64 KiB like the
    token reader. Used for the combined-diff pass, whose raw
    entries are NUL-separated and whose patch lines are
    newline-separated in one stream. Overflow keeps a hash
    suffix so two long paths sharing a prefix stay distinct
    instead of colliding at the cap."""
    buf = bytearray()
    overflow = None

    def emit(delim):
        nonlocal buf, overflow
        token = bytes(buf)
        if overflow is not None:
            token += b"\xe2\x80\xa6#" \
                + overflow.hexdigest()[:16].encode()
            overflow = None
        buf = bytearray()
        out_queue.put((token.decode("utf-8", "surrogateescape"),
                       delim))

    def feed(piece):
        nonlocal overflow
        if overflow is not None:
            overflow.update(piece)
        elif len(buf) + len(piece) > _TOKEN_CAP:
            keep = _TOKEN_CAP - len(buf)
            buf.extend(piece[:keep])
            overflow = hashlib.sha1(piece[keep:])
        else:
            buf.extend(piece)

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
                    feed(chunk[start:])
                    break
                idx = min(candidates)
                feed(chunk[start:idx])
                emit(chr(chunk[idx]))
                start = idx + 1
        if buf or overflow is not None:
            emit("")
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _git_stream(repo, cmd, deadline, reader, warnings=None):
    """Yield items from a git subprocess, enforcing the shared
    deadline and classifying failures as RepoFrescoError.
    stdin is DEVNULL (git must never prompt or read the
    terminal) and stderr is drained keeping only the first
    64 KiB, so a warning-spewing repo cannot fill a temp file."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL,
                                env=_git_env())
    except FileNotFoundError:
        raise RepoFrescoError("`git` binary not found on PATH")
    except OSError as exc:
        raise RepoFrescoError(
            f"could not run git: {exc.strerror or exc}")
    err_chunks = []

    def drain_err():
        kept = 0
        try:
            while True:
                chunk = proc.stderr.read1(65536) \
                    if hasattr(proc.stderr, "read1") \
                    else proc.stderr.read(65536)
                if not chunk:
                    break
                if kept < 65536:
                    err_chunks.append(chunk[:65536 - kept])
                    kept += len(err_chunks[-1])
        except (OSError, ValueError):
            pass

    err_thread = threading.Thread(target=drain_err,
                                  daemon=True)
    err_thread.start()
    items = queue.Queue(maxsize=256)
    threading.Thread(target=reader, args=(proc.stdout, items),
                     daemon=True).start()
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                raise RepoFrescoError(
                    "git log timed out after 180 seconds (very "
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
    err_thread.join(timeout=2)
    stderr_text = b"".join(err_chunks).decode(
        "utf-8", "surrogateescape")
    if proc.returncode != 0:
        raise _classify_log_failure(repo, stderr_text)
    if warnings is not None:
        for line in stderr_text.splitlines():
            if line.startswith("warning:") \
                    and line not in warnings:
                warnings.append(line)


def _evil_segment_reader(stream, out_queue):
    """Stateful segment reader for the combined-diff pass.

    The stream mixes NUL-terminated header/raw entries (whose
    paths may contain newlines) with a newline-terminated
    patch. Splitting on both bytes everywhere mangles a
    newline filename in the raw entries and loses its
    hotspot/line counts, so this reader tracks which part
    of the stream it is in:

    header (4 NUL segments) -> raw meta/path pairs (NUL)
    -> empty segment -> patch lines (newline) -> next header.
    Each segment is capped at 64 KiB with a hash suffix,
    like the token reader."""
    buf = bytearray()
    eof = [False]

    def refill():
        if eof[0]:
            return False
        try:
            chunk = stream.read1(65536) \
                if hasattr(stream, "read1") \
                else stream.read(65536)
        except (OSError, ValueError):
            chunk = b""
        if not chunk:
            eof[0] = True
            return False
        buf.extend(chunk)
        return True

    def peek_byte():
        while not buf and refill():
            pass
        return buf[0] if buf else None

    def peek_prefix(prefix):
        while len(buf) < len(prefix) and refill():
            pass
        return bytes(buf[:len(prefix)]) == prefix

    def read_until(delim):
        seg = bytearray()
        overflow = None

        def feed(piece):
            nonlocal overflow
            if overflow is not None:
                overflow.update(piece)
            elif len(seg) + len(piece) > _TOKEN_CAP:
                keep = _TOKEN_CAP - len(seg)
                seg.extend(piece[:keep])
                overflow = hashlib.sha1(piece[keep:])
            else:
                seg.extend(piece)

        while True:
            idx = buf.find(delim)
            if idx >= 0:
                feed(bytes(buf[:idx]))
                del buf[:idx + 1]
                found = chr(delim)
                break
            if buf:
                feed(bytes(buf))
                buf.clear()
            if not refill():
                found = ""
                break
        token = bytes(seg)
        if overflow is not None:
            token += b"\xe2\x80\xa6#" \
                + overflow.hexdigest()[:16].encode()
        return token.decode("utf-8", "surrogateescape"), found

    try:
        mode = "header"
        header_count = 0
        while True:
            if peek_byte() is None:
                break
            if mode == "header":
                text, delim = read_until(0)
                out_queue.put((text, delim))
                header_count += 1
                if header_count >= 4:
                    mode = "raw"
            elif mode == "raw":
                if peek_byte() == 0:
                    # Empty segment: patch follows, or the
                    # next commit header (clean merge).
                    text, delim = read_until(0)
                    out_queue.put((text, delim))
                    if peek_prefix(b"diff --cc") or \
                            peek_prefix(b"diff --combined"):
                        mode = "patch"
                    else:
                        mode = "header"
                        header_count = 1
                    continue
                # Raw meta segment, then its path segment
                # (either may contain newlines in the path).
                for _ in range(2):
                    text, delim = read_until(0)
                    out_queue.put((text, delim))
            else:  # patch
                if peek_byte() == 0:
                    mode = "header"
                    header_count = 0
                    continue
                text, delim = read_until(10)
                out_queue.put((text, delim or "\n"))
    except (OSError, ValueError):
        pass
    finally:
        out_queue.put(None)


def _evil_merge_commits(repo, deadline, boundary_shas,
                        warnings=None, pins=None):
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
                   "--pretty=format:%x00%H%x00%at%x00")
    for pin in pins or []:
        cmd[2:2] = ["-c", pin]
    segments = _git_stream(repo, cmd, deadline,
                           _evil_segment_reader,
                           warnings=warnings)
    current = None

    def finish(cur):
        if cur is None or cur["sha"] in boundary_shas:
            return None
        if not cur["files"] and not cur["added"] \
                and not any(cur["deleted_cols"]):
            return None
        return {"sha": cur["sha"], "author": "", "email": "",
                "date": cur.get("date") or datetime.date(1970, 1, 1),
                "subject": "",
                "files": cur["files"],
                "renames": cur.get("renames", []),
                "added_files": cur.get("added_files", []),
                "deleted_files": cur.get("deleted_files", []),
                "added": cur["added"],
                "deleted": max(cur["deleted_cols"] or [0]),
                "binary": cur["binary"], "stats_only": True,
                "files_truncated":
                    cur.get("files_truncated", False),
                "date_clamped": cur.get("date_clamped", False)}

    pending_path = 0
    pending_date = False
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
                    # Byte budget like the main pass: a merge
                    # touching 200,000 long paths must not
                    # hold them all. patch_kinds stays a
                    # bytearray so line counting stays aligned
                    # even past the cap.
                    if current["files_bytes"] + len(paths[0]) \
                            <= 8 * 1024 * 1024:
                        current["files"].append(paths[0])
                        current["files_bytes"] += len(paths[0])
                        status = current.get("status", "")
                        if status and all(
                                ch == "A" for ch in status):
                            current["added_files"].append(
                                paths[0])
                        if status and all(
                                ch == "D" for ch in status):
                            current["deleted_files"].append(
                                paths[0])
                    else:
                        current["files_truncated"] = True
                    current["patch_kinds"].append(
                        1 if current.get(
                            "pending_gitlink") else 0)
            continue
        if pending_date and delim == "\x00":
            if current is not None:
                current["date"] = _parse_date(text)
                # A clamped merge date must follow the same
                # --year rule as the merge commit itself, or
                # its extras leak into the clamped year.
                current["date_clamped"] = \
                    _date_was_clamped(text)
            pending_date = False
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
                       "width": 2, "in_hunk": False,
                       "date": None, "date_clamped": False,
                       "patch_kinds": bytearray(),
                       "patch_idx": 0, "files_bytes": 0,
                       "files_truncated": False,
                       "pending_gitlink": False,
                       "patch_gitlink": False}
            pending_path = 0
            pending_date = True
            continue
        if current is None:
            continue
        if delim == "\x00" and text.startswith(":"):
            status = text.rsplit(" ", 1)[-1]
            # Combined raw never emits R/C entries (a rename is
            # AA + DD); each entry carries exactly one path.
            # Modes tell a pure gitlink (160000 on every side)
            # apart: its patch is one "Subproject commit" line
            # per side, which is a hotspot touch with 0 lines,
            # not +1/-1. A gitlink<->file typechange keeps the
            # file side's lines.
            fields = text.split()
            modes = [f.lstrip(":") for f in fields
                     if re.fullmatch(r":*\d{6}", f)]
            current["pending_gitlink"] = bool(modes) and \
                "160000" in modes and all(
                    mode in ("160000", "000000")
                    for mode in modes)
            pending_path = 1
            current["status"] = status
            current["paths"] = []
            continue
        if delim == "\n":
            if text.startswith("diff --cc") or \
                    text.startswith("diff --combined"):
                current["in_hunk"] = False
                # Patch sections arrive in raw-entry order.
                idx = current["patch_idx"]
                current["patch_gitlink"] = bool(
                    current["patch_kinds"][idx]) \
                    if idx < len(current["patch_kinds"]) \
                    else False
                current["patch_idx"] = idx + 1
            elif text.startswith("Binary files"):
                if not current.get("patch_gitlink"):
                    current["binary"] += 1
            else:
                m = re.match(r"(@{3,}) ", text)
                if m:
                    current["width"] = len(m.group(1)) - 1
                    current["in_hunk"] = True
                elif current["in_hunk"] and \
                        not current.get("patch_gitlink") and \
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
            f"--add safe.directory "
            f"{shlex.quote(os.path.abspath(repo))}")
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
                    f"(`git -C {shlex.quote(repo)} "
                    f"symbolic-ref HEAD "
                    f"refs/heads/<branch>`) and retry")
            return RepoFrescoError(
                f"HEAD has no commits (unborn/orphan branch?) in "
                f"{repo}, but other refs do — check out a "
                f"branch with history and retry")
        return RepoFrescoError(
            f"repository has no commits yet: {repo}")
    if "missing" in stderr_text or "unable to read" in stderr_text \
            or "promisor" in stderr_text:
        if is_shallow(repo):
            return RepoFrescoError(
                f"shallow clone {repo} is missing objects "
                f"beyond its boundary and RepoFresco never "
                f"fetches — run `git -C {shlex.quote(repo)} "
                f"fetch --unshallow` yourself first, "
                f"then retry")
        # Partial clone with objects not fetched. Lazy fetching is
        # disabled on purpose: RepoFresco never uses the network.
        return RepoFrescoError(
            f"repository {repo} is missing objects (partial "
            f"clone?) and RepoFresco never fetches — fetch the "
            f"missing history yourself first (e.g. "
            f"`git -C {shlex.quote(repo)} fetch --refetch` "
            f"or a full clone), then retry")
    return RepoFrescoError(f"not a git repository: {repo} ({detail})")


def read_stats(repo, progress=None, year=None, wrapped=False):
    """Stream HEAD's history and return aggregated stats.

    Raises RepoFrescoError with a plain-language message and the
    next step to try. `year` keeps only commits whose UTC
    author date falls in that year (evil-merge extras follow
    their merge commit's author date). `wrapped` (with `year`)
    switches the rhythm to that year's twelve monthly buckets.
    """
    _preflight_special_files(repo)
    _validate_repo(repo)
    _check_special_files(repo)
    git_dir = _git_ok(repo, "rev-parse", "--absolute-git-dir")
    if git_dir:
        import stat as stat_mod
        for rel in (os.path.join("info", "attributes"),
                    os.path.join("info", "exclude"),
                    os.path.join("objects", "info",
                                 "alternates")):
            path = os.path.join(git_dir, rel)
            try:
                mode = os.stat(path).st_mode
            except OSError:
                continue
            if not stat_mod.S_ISREG(mode):
                raise RepoFrescoError(
                    f"{path} is not a regular file (FIFO or "
                    f"device); git would block reading it — "
                    f"replace it with a regular file and retry")
    shallow = is_shallow(repo)
    boundary = shallow_shas(repo) if shallow else frozenset()
    git_warnings = []
    if boundary is None:
        git_warnings.append(
            "warning: could not read the shallow boundary; "
            "boundary file/line counts may be inflated")
        boundary = frozenset()
    # One 180-second budget for the whole run (set in main);
    # the log passes share whatever is left of it.
    deadline = _DEADLINE[0] or (time.monotonic() + 180)
    pins = _diff_driver_pins(repo)
    if pins is None:
        git_warnings.append(
            "warning: too many diff drivers configured to pin; "
            "binary/text detection may follow repo config")
        pins = []
    main = _parse_tokens(_git_stream(
        repo, _log_command(repo, pins=pins,
                           mailmap=_head_mailmap(repo)),
        deadline, _token_reader, warnings=git_warnings))
    evil = _evil_merge_commits(repo, deadline, boundary,
                               warnings=git_warnings,
                               pins=pins)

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

    stream = chained()
    if year is not None:
        stream = (c for c in stream
                  if c["date"] is not None
                  and c["date"].year == year
                  and not c.get("date_clamped"))
    # HEAD's tree breaks rename/rename DAG ties: a lineage
    # whose name survives at HEAD wins the shared ancestor
    # over a deleted sibling name (see compute_stats).
    state, listing = _git_query(
        repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    head_paths = frozenset()
    if state == "ok" and listing:
        paths = [path for path in listing.split("\x00") if path]
        if len(paths) <= 200000:
            head_paths = frozenset(paths)
        else:
            git_warnings.append(
                "HEAD tree too large to verify rename "
                "lineage tie-breaks; a hotspot may credit a "
                "deleted sibling name")
    stats = compute_stats(
        stream, boundary_shas=boundary, progress=progress,
        head_paths=head_paths,
        wrapped_year=year if wrapped else None)
    stats["git_warnings"] = git_warnings
    stats["shallow"] = shallow
    if stats["total"] == 0:
        if year is not None:
            raise RepoFrescoError(
                f"no commits with an author date in {year} "
                f"in {repo} — drop --year/--wrapped or pick "
                f"another year")
        raise RepoFrescoError(
            f"repository has no commits yet: {repo}")
    return stats


def read_history(repo):
    """Return the commit list for `repo` (materialized; the CLI
    streams via read_stats instead). Kept for tests/tools."""
    _preflight_special_files(repo)
    _validate_repo(repo)
    _check_special_files(repo)
    timeout = _query_timeout()
    if timeout is None:
        raise RepoFrescoError(
            "git log timed out after 180 seconds (very large "
            "history?)")
    # Materialized API, so stdout is capped instead of buffered
    # without bound; the CLI streams via read_stats.
    err_chunks = []
    rc, out, huge = _run_capped(
        _log_command(repo, mailmap=_head_mailmap(repo)),
                                64 * 1024 * 1024,
                                max(timeout, 180)
                                if _DEADLINE[0] is None
                                else timeout,
                                err_out=err_chunks)
    if huge:
        raise RepoFrescoError(
            "history too large to materialize (over 64 MiB of "
            "log output); use the CLI, which streams")
    if rc is None:
        raise RepoFrescoError(
            "git log timed out after 180 seconds (very large "
            "history?)")
    if rc != 0:
        raise _classify_log_failure(
            repo, b"".join(err_chunks).decode(
                "utf-8", "surrogateescape"))
    commits = parse_log(out.decode("utf-8", "surrogateescape"))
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
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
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
        text.encode("utf-8", "surrogateescape")).hexdigest()[:16]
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
                  progress=None, head_paths=frozenset(),
                  wrapped_year=None):
    """Aggregate an iterable of commits (newest first) without
    retaining it. Memory is bounded by distinct authors, files,
    and days — not by history size.

    File lineage: walking newest-first, `active` maps each path
    to the lineage (generation) that occupies it on the newer
    side of the cursor. A rename continues its lineage under
    the old name; a creation ends a lineage going backwards and
    a deletion starts one, so a name reused by an unrelated
    file (deleted, then recreated; renamed away, then reused
    as another rename's target) is a separate hotspot even
    though the display name is identical. Lineages are counted
    by id, labelled by their newest name.

    DAG ties: two branches can rename one ancestor file to
    different names (a->b on one, a->c on the other, merge
    keeps b). A single linear `active` map would credit the
    shared ancestor touches to whichever branch is walked
    last — possibly the deleted c.txt. When `head_paths` is
    known, a lineage whose label survives at HEAD wins the
    claim on the ancestor path; the losing branch keeps its
    own touches under its own name.

    `wrapped_year` switches the rhythm to that calendar year's
    twelve monthly buckets (empty months kept visible); the
    caller pre-filters commits to the year, as `--year` does.
    """
    if wrapped_year is not None and not 1 <= wrapped_year <= 9999:
        raise ValueError("wrapped_year must be between 1 and 9999")
    head_keys = {_label_key(path) for path in head_paths}
    per_day = collections.Counter()
    authors = collections.Counter()
    author_display = {}
    lineage_counts = collections.Counter()
    lineage_labels = {}   # id -> display label (newest name)
    active = {}           # label_key(path) -> lineage id
    next_lineage = [0]
    total = added = deleted = binary_touches = 0
    clamped_dates = 0
    counts_capped = False
    first = last = None
    non_utf8 = False

    def lineage_for(path):
        nonlocal counts_capped
        key = _label_key(path)
        lid = active.get(key)
        if lid is None:
            if len(lineage_labels) >= 200000:
                # Distinct-file cap: exact hotspot_count would
                # need unbounded memory. Overflow touches share
                # one bucket and the poster labels the count a
                # lower bound instead of OOMing.
                counts_capped = True
                return -1
            lid = next_lineage[0]
            next_lineage[0] += 1
            lineage_labels[lid] = key
            active[key] = lid
        return lid

    def credit_files(c):
        """Credit this commit's file touches to lineages, then
        move `active` to the older side of the commit. All
        resolutions snapshot the pre-commit mapping first, so a
        rename swap (a->b, b->a) or rename+recreate in one
        commit resolves against the newer state."""
        nonlocal counts_capped
        if c.get("files_truncated"):
            counts_capped = True
        renames = [(o, n) for o, n in c.get("renames", [])
                   if o and n]
        copies = [(o, n) for o, n in c.get("copies", [])
                  if o and n]
        added_files = list(c.get("added_files", []))
        deleted_files = list(c.get("deleted_files", []))
        # Snapshot: resolve every touched path before mutating.
        if len(c["files"]) > 200000:
            counts_capped = True
            c = dict(c, files=c["files"][:200000])
        resolved = {}
        for path in c["files"]:
            if path not in resolved:
                resolved[path] = lineage_for(path)
        for _old, new in renames + copies:
            if new not in resolved:
                resolved[new] = lineage_for(new)
        for path in added_files + deleted_files:
            if path not in resolved:
                resolved[path] = lineage_for(path)
        credited = set()
        for path in c["files"]:
            credited.add(resolved[path])
        lineage_counts.update(sorted(credited))
        def claim(path, lid):
            """Point `path` (older side) at lineage `lid`,
            unless another lineage already claimed it and
            that claim is at least as good: a HEAD-surviving
            label beats a deleted one, first claim wins
            otherwise (rename/rename DAG, see docstring)."""
            nonlocal counts_capped
            key = _label_key(path)
            existing = active.get(key)
            if existing is not None and existing != lid and \
                    lineage_labels.get(existing) != key:
                # Another branch's rename already claimed
                # this ancestor path. (An existing lineage
                # labelled with the path itself is a recreated
                # generation occupying it; the older rename
                # takes over going backwards.)
                existing_head = lineage_labels.get(
                    existing) in head_keys
                new_head = lineage_labels.get(lid) \
                    in head_keys
                if existing_head or not new_head:
                    return
            if key in active or len(active) < 200000:
                active[key] = lid
            else:
                counts_capped = True

        # Move to the older side: creations and rename/copy
        # targets did not exist before this commit; rename
        # sources and deleted files did.
        for path in added_files:
            if active.get(_label_key(path)) == resolved[path]:
                del active[_label_key(path)]
        for _old, new in renames + copies:
            if active.get(_label_key(new)) == resolved[new]:
                del active[_label_key(new)]
        for old, new in renames:
            claim(old, resolved[new])
        for path in deleted_files:
            claim(path, resolved[path])
        return resolved

    for c in commits:
        if c.get("stats_only"):
            # Evil-merge extras: files/lines only; the merge
            # commit itself was already counted in the main pass.
            added += c["added"]
            deleted += c["deleted"]
            binary_touches += c.get("binary", 0)
            non_utf8 = non_utf8 or any(
                _has_surrogate(path) for path in c["files"])
            credit_files(c)
            continue
        total += 1
        if progress and total % 50000 == 0:
            progress(total)
        day = c["date"]
        if day in per_day or len(per_day) < 400000:
            per_day[day] += 1
        else:
            counts_capped = True
        first = day if first is None or day < first else first
        last = day if last is None or day > last else last
        if c.get("date_clamped"):
            clamped_dates += 1
        # NFC: the same author committed from macOS (NFD) and
        # Linux (NFC) is one person, not two. Invisible format
        # characters (ZWSP, bidi marks) do not make a new person
        # either. Identity is (name, email): same name with a
        # different email is a different author entry, shown
        # disambiguated; .mailmap is the merge mechanism.
        author = _identity_name(c["author"])
        if not any(not unicodedata.combining(ch)
                   and ch.isprintable() and not ch.isspace()
                   for ch in author):
            author = "(unnamed author)"
        non_utf8 = non_utf8 or _has_surrogate(author)
        email = unicodedata.normalize(
            "NFC", c.get("email", "")).strip().lower()
        # Same email under case variants of one name is one
        # author; the first-seen spelling is displayed.
        identity = (author.casefold() if email else author) \
            + "\x00" + email
        akey = author_display.setdefault(
            identity, _label_key(author + "\x00" + email))
        if akey in authors or len(authors) < 200000:
            authors[akey] += 1
        else:
            counts_capped = True
        if c["sha"] in boundary_shas:
            # Shallow boundary: git diffed it against the empty
            # tree; counting that would inflate LINES/hotspots
            # with the whole tree. The commit itself counts.
            continue
        added += c["added"]
        deleted += c["deleted"]
        binary_touches += c.get("binary", 0)
        for path in c["files"]:
            non_utf8 = non_utf8 or _has_surrogate(path)
        credit_files(c)
    if total == 0:
        return {"total": 0, "authors": [], "author_count": 0,
                "hotspots": [], "first": None, "last": None,
                "active_days": 0, "busiest_day": None,
                "busiest_count": 0, "added": 0, "deleted": 0,
                "longest_streak": 0,
                "rhythm": ("commits per week", []),
                "hotspot_count": 0, "binary_touches": 0,
                "clamped_dates": 0, "counts_capped": False,
                "non_utf8_labels": False,
                "wrapped_year": wrapped_year}
    # Ties go to the earliest day (documented, deterministic).
    busiest_day, busiest_count = max(
        per_day.items(),
        key=lambda kv: (kv[1], -kv[0].toordinal()))
    # Hotspot keys stay plain paths unless two lineages share a
    # display name; then a generation suffix keeps them apart
    # (the renderer strips it and hash-disambiguates).
    label_totals = collections.Counter(lineage_labels.values())
    hotspot_items = []
    for lid, count in lineage_counts.items():
        label = lineage_labels.get(lid, "(more files)")
        if label_totals[label] > 1:
            label = f"{label}\x00{lid}"
        hotspot_items.append((label, count))
    return {
        "total": total,
        # Only the displayed top entries are sorted out of the
        # counters; sorting every distinct author/file of a huge
        # history just to show 6/3 is wasted work.
        "authors": heapq.nlargest(6, authors.items(),
                                  key=lambda kv: kv[1]),
        "author_count": len(authors),
        "hotspots": heapq.nlargest(3, hotspot_items,
                                   key=lambda kv: kv[1]),
        "first": first,
        "last": last,
        "active_days": len(per_day),
        "busiest_day": busiest_day,
        "busiest_count": busiest_count,
        "added": added,
        "deleted": deleted,
        "longest_streak": _longest_streak(sorted(per_day)),
        "rhythm": (_wrapped_rhythm(per_day, wrapped_year)
                   if wrapped_year is not None
                   else _rhythm(per_day)),
        "hotspot_count": len(lineage_counts),
        "binary_touches": binary_touches,
        "clamped_dates": clamped_dates,
        "counts_capped": counts_capped,
        "non_utf8_labels": non_utf8,
        "wrapped_year": wrapped_year,
    }


def _longest_streak(sorted_days):
    best = run = 1
    for prev, cur in zip(sorted_days, sorted_days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        best = max(best, run)
    return best if sorted_days else 0


def _wrapped_rhythm(per_day, year):
    """Twelve monthly buckets for one calendar year, January to
    December, empty months kept visible: a wrapped poster shows
    the whole year, not just the span between first and last
    commit. Commits outside the year (the caller pre-filters)
    are not bucketed."""
    counts = collections.Counter()
    for day, n in per_day.items():
        if day.year == year:
            counts[day.month] += n
    return ("commits per month",
            [(datetime.date(year, month, 1), counts.get(month, 0))
             for month in range(1, 13)])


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
    # The 4000-char bound is for display labels; an explicit
    # larger limit (the <desc> caveat text, which the footer
    # points readers to for the full list) must not be
    # silently cut back to 4000.
    text = str(text)[:max(4000, limit or 0)]
    # Control characters (from a filename, author, or --title) are
    # invalid in XML 1.0 and would make the whole SVG unrenderable.
    # Lone surrogates (non-UTF-8 names kept distinct internally via
    # surrogateescape) render as the replacement character.
    text = re.sub(r"[\ud800-\udfff]", "�", text)
    text = _BIDI.sub("", text)
    # Invisible format characters (ZWSP, word joiner, bidi marks)
    # would make distinct labels look identical; ZWJ/ZWNJ stay.
    text = "".join(
        ch for ch in text
        if ch in "\u200c\u200d"
        or unicodedata.category(ch) != "Cf")
    # Zalgo flood: thousands of combining marks on one base
    # character are one zero-width cluster, so truncation and
    # width estimates never shrink it and the SVG text node
    # balloons. Keep a few marks per base (legit stacked
    # diacritics), drop the excess.
    kept, marks = [], 0
    for ch in text:
        if unicodedata.combining(ch) or \
                unicodedata.category(ch).startswith("M"):
            marks += 1
            if marks > 4:
                continue
        else:
            marks = 0
        kept.append(ch)
    text = "".join(kept)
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
        elif ch in "—…★●ŒÆ©™✨" or \
                ("\u0400" <= ch <= "\u04ff" and ch.isupper()):
            total += 1.0
        elif ch in "mw%":
            total += 0.88
        elif ch in "æœßøåðþ":
            total += 0.92
        elif "\u0370" <= ch <= "\u03ff":
            total += 0.85  # Greek (omega ~0.78em)
        elif unicodedata.category(ch) == "Lt":
            total += 1.05
        elif ch in "⸻⸺‱":
            total += 2.9
        elif "\ufb00" <= ch <= "\ufb06":
            total += 0.78  # ligatures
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
    est = _est_em(plain) * 1.08 * (1.06 if weight == "bold" else 1.0)
    if max_width and est * size > max_width:
        # Shrink the font first: every SVG renderer honours
        # font-size, while some ignore textLength and would let
        # the text overflow. textLength remains only as the last
        # resort below the minimum readable size. Short labels
        # keep their natural size (and the demo poster is stable).
        size = max(11, int(max_width / max(est, 0.1)))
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
    seen = {}
    for full, display in pairs:
        if displays.count(visual(display)) > 1 \
                and full != display:
            # Ordinal suffix, not an email-derived hash: the
            # poster must not become a guessing oracle.
            seen[visual(display)] = \
                seen.get(visual(display), 0) + 1
            display = f"{display} #{seen[visual(display)]}"
        out.append(display)
    return out


def _bars(x, y, w, rows, color_offset=0, ink=INK, muted=MUTED,
          accents=ACCENTS):
    """Horizontal labelled bars. rows: [(label, value), ...]"""
    out = []
    if not rows:
        return [_text(x, y + 16, "no data", 15, muted)]
    displays = _disambiguate(
        [(label, _truncate(_clean(label.split("\x00")[0]), 34))
         for label, _ in rows])
    top = max(v for _, v in rows) or 1
    for i, ((label, value), display) in enumerate(
            zip(rows, displays)):
        ry = y + i * 34
        out.append(_text(x, ry + 15, display, 15, ink,
                         max_width=w - 76))
        bw = max(4, (w - 90) * value / top)
        out.append(f'<rect x="{_fmt(x)}" y="{ry + 20}" '
                   f'width="{bw:.1f}" height="7" rx="3.5" '
                   f'fill="{accents[(i + color_offset) % len(accents)]}"/>')
        out.append(_text(x + w, ry + 15, f"{value:,}", 15, muted,
                         anchor="end", max_width=68))
    return out


def _wrap_note(note, max_width, size):
    """Wrap the caveat note into at most three footer lines at a
    readable size. Squeezing every caveat onto the subtitle
    line shrank it to 9pt exactly when the caveats mattered;
    the full text always remains in <desc> and on stderr."""
    segments = [seg.strip() for seg in note.split("; ")
                if seg.strip()]
    lines, current = [], ""
    for seg in segments:
        candidate = f"{current}; {seg}" if current else seg
        if _est_em(candidate) * size <= max_width:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        # A single segment wider than a line wraps by words.
        while _est_em(seg) * size > max_width and " " in seg:
            words, take = seg.split(" "), []
            while words and _est_em(
                    " ".join(take + [words[0]])) * size \
                    <= max_width:
                take.append(words.pop(0))
            if not take:
                break
            lines.append(" ".join(take))
            seg = " ".join(words)
        current = seg
    if current:
        lines.append(current)
    if len(lines) > 3:
        extra = len(lines) - 3
        lines = lines[:3]
        lines[2] = (_truncate(lines[2], 120).rstrip("…")
                    + f"… (+{extra} more lines in "
                      f"<desc>/stderr)")
    return lines


_THEMES = {
    "dark": {"bg": BG, "panel": PANEL, "ink": INK,
             "muted": MUTED, "accents": ACCENTS},
    "light": {"bg": "#faf6ef", "panel": "#ffffff",
              "ink": "#2b2118", "muted": "#6f6152",
              "accents": ["#c2512f", "#9a7414", "#3f7d5c",
                          "#a06a1c", "#bc6c25"]},
}


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul",
           "Aug", "Sep", "Oct", "Nov", "Dec")


def render_svg(title, stats, note=None, theme="dark",
               wrapped_year=None):
    if not stats.get("total"):
        raise ValueError("cannot render a poster with no commits")
    if wrapped_year is None:
        wrapped_year = stats.get("wrapped_year")
    pal = _THEMES.get(theme, _THEMES["dark"])
    bg, panel = pal["bg"], pal["panel"]
    ink, muted = pal["ink"], pal["muted"]
    accents = pal["accents"]
    label, buckets = stats["rhythm"]
    caveat = (f" Caveats: {_esc(note, 8000)}." if note else "")
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" '
        f'height="{H}" viewBox="0 0 {W} {H}" role="img" '
        f'lang="en" '
        f'aria-labelledby="poster-title poster-desc">',
        f'<title id="poster-title">{_esc(title, 200)} — '
        + (f'{wrapped_year} wrapped git history poster'
           if wrapped_year is not None
           else 'git history poster') + '</title>',
        f'<desc id="poster-desc">'
        + (f'{wrapped_year} wrapped: ' if wrapped_year is not None
           else '')
        + 'Git history poster for '
        f'{_esc(title, 200)}: '
        f'{stats["total"]:,} '
        f'{"commit" if stats["total"] == 1 else "commits"} by '
        f'{stats.get("author_count", len(stats["authors"])):,} '
        f'{"author" if stats.get("author_count", 0) == 1 else "authors"}, '
        f'{stats["first"].isoformat()} to '
        f'{stats["last"].isoformat()} (author dates, UTC). '
        f'{stats["active_days"]:,} active days, longest '
        f'streak {stats["longest_streak"]} days, lines '
        f'+{stats["added"]:,} / -{stats["deleted"]:,}.'
        f'{caveat}</desc>',
        f'<clipPath id="poster-clip"><rect width="{W}" '
        f'height="{H}"/></clipPath>',
        f'<g clip-path="url(#poster-clip)">',
        f'<rect width="{W}" height="{H}" fill="{bg}"/>',
    ]
    if wrapped_year is not None:
        # Segmented accent strip: the wrapped poster's marker.
        seg = W / len(accents)
        for i, color in enumerate(accents):
            parts.append(
                f'<rect x="{_fmt(i * seg)}" y="0" '
                f'width="{_fmt(seg)}" height="8" fill="{color}"/>')
    else:
        parts.append(f'<rect x="0" y="0" width="{W}" height="8" '
                     f'fill="{accents[0]}"/>')
    subtitle = (f"{wrapped_year} WRAPPED   ·   "
                if wrapped_year is not None else "")
    parts += [
        _text(56, 72, title, 44, ink, weight="bold", limit=44,
              max_width=W - 112),
        _text(56, 104,
              subtitle
              + f"{stats['first'].isoformat()} → "
              f"{stats['last'].isoformat()}"
              f"   ·   painted by RepoFresco", 17, muted,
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
        parts.append(f'<rect x="{x:.0f}" y="124" width="{cw:.0f}" '
                     f'height="84" rx="12" fill="{panel}"/>')
        parts.append(_text(x + 18, 154, k, 12, muted,
                           spacing="1.5"))
        # Shrink to fit instead of truncating: a truncated LINES
        # value ("+20,987,654,130 /…") silently hides the deleted
        # count of exactly the large repos that need the poster.
        vsize = 25
        if _est_em(v) * vsize > cw - 36:
            vsize = max(13, int((cw - 36) / _est_em(v)))
        parts.append(_text(x + 18, 188, v, vsize, ink,
                           weight="bold",
                           limit=48, max_width=cw - 36))

    # Rhythm chart (left, wide)
    px, py, pw, ph = 56, 224, 660, 250
    parts.append(f'<rect x="{px}" y="{py}" width="{pw}" '
                 f'height="{ph}" rx="12" fill="{panel}"/>')
    parts.append(_text(px + 22, py + 34, "RHYTHM", 12, muted,
                       spacing="1.5"))
    parts.append(_text(px + pw - 22, py + 34,
                       label + " (bucket start)", 13, muted,
                       anchor="end"))
    peak = max((c for _, c in buckets), default=0) or 1
    chart_w, chart_h = pw - 44, ph - 96
    slot = chart_w / max(len(buckets), 1)
    bw = max(2.0, slot * 0.68)
    base = py + ph - 40
    for i, (day, count) in enumerate(buckets):
        bh = chart_h * count / peak
        x = px + 22 + i * slot + (slot - bw) / 2
        color = accents[0] if count == peak else accents[2]
        parts.append(f'<rect x="{x:.1f}" y="{base - bh:.1f}" '
                     f'width="{bw:.1f}" height="{max(bh, 2) if count else 0:.1f}" '
                     f'rx="2" fill="{color}" opacity="0.92">'
                     f'<title>{day.isoformat()}: {count}</title>'
                     f'</rect>')
    if wrapped_year is not None:
        for i, (day, _count) in enumerate(buckets):
            parts.append(_text(
                px + 22 + i * slot + slot / 2, base + 24,
                _MONTHS[day.month - 1], 12, muted,
                anchor="middle"))
    else:
        parts.append(_text(px + 22, base + 24,
                           buckets[0][0].isoformat(), 12, muted))
        if len(buckets) > 1:
            parts.append(_text(px + pw - 22, base + 24,
                               buckets[-1][0].isoformat(), 12,
                               muted, anchor="end"))
    parts.append(_text(px + 118, py + 34, f"peak {peak}", 13,
                       muted))

    # Authors + hotspots (right column)
    rx, rw = 740, 404
    parts.append(f'<rect x="{rx}" y="{py}" width="{rw}" '
                 f'height="{ph}" rx="12" fill="{panel}"/>')
    author_count = stats.get("author_count",
                             len(stats["authors"]))
    parts.append(_text(
        rx + 22, py + 34,
        "AUTHORS" if author_count <= 6
        else f"AUTHORS (top 6 of {author_count:,})",
        12, muted, spacing="1.5"))
    parts.extend(_bars(rx + 22, py + 46, rw - 44,
                       stats["authors"][:6],
                       ink=ink, muted=muted,
                       accents=accents))

    hy = 490
    hotspot_count = stats.get("hotspot_count",
                              len(stats["hotspots"]))
    parts.append(_text(
        56, hy,
        "FILE HOTSPOTS (touches)" if hotspot_count <= 3
        else f"FILE HOTSPOTS (top 3 of {hotspot_count:,} "
             f"files ever touched, by touches)",
        12, muted, spacing="1.5"))
    hot = stats["hotspots"][:3]
    displays = _disambiguate(
        [(p, _truncate_tail(_clean(p.split("\x00")[0]), 37))
         for p, _ in hot])
    parts.append(_text(
        56, hy + 28,
        "   ·   ".join(f"{d} ({n})"
                       for d, (_, n) in zip(displays, hot))
        or "no files",
        16, ink, max_width=W - 112))
    milestone = (
        f"busiest day {stats['busiest_day'].isoformat()} "
        f"({stats['busiest_count']} "
        f"{'commit' if stats['busiest_count'] == 1 else 'commits'})")
    if wrapped_year is not None and buckets:
        # Ties go to the earliest month, like busiest day.
        month_day, month_count = max(
            buckets, key=lambda kv: (kv[1], -kv[0].month))
        milestone += (
            f"   ·   busiest month "
            f"{_MONTHS[month_day.month - 1]} {wrapped_year} "
            f"({month_count} "
            f"{'commit' if month_count == 1 else 'commits'})"
            f"   ·   author dates in UTC")
    else:
        milestone += (
            f"   ·   "
            f"earliest author date {stats['first'].isoformat()}"
            f"   ·   latest author date "
            f"{stats['last'].isoformat()} (UTC)")
    parts.append(_text(56, hy + 58, milestone, 15, muted,
                       max_width=W - 112))
    if note:
        for i, line in enumerate(
                _wrap_note(_clean(note), W - 112, 13)):
            parts.append(_text(56, hy + 84 + i * 20, line, 13,
                               muted, max_width=W - 112))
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
        super().error(_sanitize_terminal(message))


def _is_git_pointer(path):
    """True when `path` is a real `.git` entry: a gitdir
    pointer file or a git directory (HEAD inside). An
    ordinary file/directory that merely happens to be named
    `.git` is not one and must not be refused as output."""
    try:
        if os.path.isdir(path):
            return os.path.isfile(os.path.join(path, "HEAD"))
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read(512).startswith(b"gitdir:")
    except OSError:
        return False
    return False


def _tracked_output_warnings(output, repo):
    """Warn when the output would overwrite a file tracked
    by git — in this worktree, another linked worktree, or
    an initialized submodule. Checking only the current
    worktree silently overwrote tracked files elsewhere."""
    warnings = []
    out_real = os.path.realpath(output)
    out_abs = os.path.abspath(output)
    roots = []
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
    if top:
        roots.append(top)
    # The output may land in an unrelated/nested repository;
    # its tracked files deserve the same warning.
    for candidate in (os.path.dirname(out_real),
                      os.path.dirname(out_abs)):
        if candidate and os.path.isdir(candidate):
            other_top = _git_ok(candidate, "rev-parse",
                                "--show-toplevel")
            if other_top:
                roots.append(other_top)
    state, listing = _git_query(repo, "worktree", "list",
                                "--porcelain", "-z")
    if state == "ok" and listing:
        current = {}
        for field in listing.split("\x00") + [""]:
            if field.startswith("worktree "):
                if current.get("path") and \
                        not current.get("bare"):
                    roots.append(current["path"])
                current = {"path": field[9:]}
            elif field == "bare":
                current["bare"] = True
            elif field == "" and current:
                if current.get("path") and \
                        not current.get("bare"):
                    roots.append(current["path"])
                current = {}

    def rel_inside(candidate, root):
        try:
            rel = os.path.relpath(candidate,
                                  os.path.realpath(root))
        except ValueError:
            return None
        if rel == ".." or rel.startswith(".." + os.sep):
            return None
        return rel.replace(os.sep, "/")

    queue = [(root, 0) for root in roots]
    seen = set()
    checked = 0
    while queue:
        root, depth = queue.pop(0)
        root_real = os.path.realpath(root)
        if root_real in seen:
            continue
        seen.add(root_real)
        rels = [rel for rel in (rel_inside(out_real, root),
                                rel_inside(out_abs, root))
                if rel and rel != "."]
        if not rels:
            continue  # output elsewhere; submodules are inside
        checked += 1
        if checked > 32:
            warnings.append(
                f"could not verify output {output} is not "
                f"tracked by git (too many worktrees/"
                f"submodules)")
            break
        state, stage = _git_query(root, "ls-files", "-s", "-z")
        if state != "ok":
            warnings.append(
                f"could not verify output {output} is not "
                f"tracked by git in {root}")
            continue
        tracked, gitlinks = set(), []
        for rec in (stage or "").split("\x00"):
            if "\t" not in rec:
                continue
            meta, path = rec.split("\t", 1)
            tracked.add(path)
            if meta.startswith("160000 "):
                gitlinks.append(path)
        folded = {path.casefold() for path in tracked} \
            if os.name == "nt" or \
            sys.platform.startswith("darwin") else set()
        if any(rel in tracked or rel.casefold() in folded
               for rel in rels):
            where = "" if top and root_real == \
                os.path.realpath(top) else f" in {root}"
            warnings.append(
                f"output {output} is tracked by git{where}; "
                f"it will be overwritten")
            return warnings
        if depth < 5:
            for link in gitlinks:
                sub = os.path.join(root, link)
                if os.path.isdir(sub):
                    queue.append((sub, depth + 1))
    return warnings


def _check_output(output, repo):
    """Refuse special files (FIFO/device) instead of blocking or
    silently discarding, refuse writing inside the repository's
    git directory (including bare/separate git dirs and hardlinks
    to its files), and warn on symlink-following and overwriting
    a tracked file. Returns warning strings."""
    warnings = []
    if output == "-":
        return warnings
    if output.endswith(("/", os.sep)) and \
            output not in ("/", os.sep):
        # realpath() would strip the slash and silently
        # overwrite the file it names, or create it where a
        # directory was meant.
        raise RepoFrescoError(
            f"output {output} ends with a slash — drop the "
            f"trailing slash to write that file, or give a "
            f"file inside the directory, e.g. "
            f"-o {output}poster.svg")
    if os.path.basename(os.path.abspath(output)).casefold() \
            == ".git" or os.path.basename(
                os.path.realpath(output)).casefold() == ".git":
        # Case-insensitive filesystems (macOS/Windows) treat
        # `.GIT` as the pointer itself; on a case-sensitive
        # filesystem it is an ordinary distinct file.
        top = _git_ok(repo, "rev-parse",
                      "--show-toplevel") if repo else None
        parent = os.path.dirname(os.path.abspath(output))
        exact = os.path.basename(
            os.path.abspath(output)) == ".git"
        case_insensitive = os.name == "nt" or \
            sys.platform.startswith("darwin")
        if _is_git_pointer(output) or \
                _is_git_pointer(os.path.realpath(output)) or \
                (top and os.path.realpath(parent) ==
                 os.path.realpath(top) and
                 (exact or case_insensitive)):
            raise RepoFrescoError(
                "output would overwrite a .git pointer file "
                "and break the worktree — choose another "
                "-o path")
    if output in ("/dev/stdout", "/dev/stderr") or \
            output.startswith("/dev/fd/"):
        raise RepoFrescoError(
            f"output {output} would mix the poster with the "
            f"status message — use '-o -' for stdout")
    if os.path.lexists(output) and not os.path.isfile(output) \
            and not (os.path.islink(output)
                     and not os.path.exists(output)):
        # A dangling symlink is writable through its target
        # path; a FIFO/device/directory is not.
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
    if os.name == "nt":
        base = os.path.basename(output)
        if ":" in base or base.endswith((".", " ")):
            raise RepoFrescoError(
                f"output {output} uses a Windows alternate "
                f"data stream or trailing dot/space; choose "
                f"a plain file name")
    out_real = os.path.realpath(output)
    parts = out_real.split(os.sep)
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo) if repo else None
    for i in range(1, len(parts)):
        candidate = os.sep.join(parts[:i + 1])
        if os.path.isfile(os.path.join(candidate, "HEAD")) \
                and os.path.isfile(os.path.join(
                    candidate, "config")) \
                and os.path.isdir(os.path.join(
                    candidate, "objects")) \
                and os.path.isdir(os.path.join(
                    candidate, "refs")):
            if top:
                try:
                    rel = os.path.relpath(
                        candidate, os.path.realpath(top))
                except ValueError:
                    rel = ".."
                if rel != ".." and not rel.startswith(
                        ".." + os.sep):
                    # A tracked fake-git fixture inside the
                    # worktree (test data mimicking a git
                    # dir) is not a repository to corrupt.
                    state, tracked = _git_query(
                        top, "ls-files", "-z", "--",
                        ":(literal)" + rel.replace(
                            os.sep, "/") + "/")
                    if state == "ok" and tracked:
                        continue
            raise RepoFrescoError(
                f"output {output} is inside a git directory "
                f"({candidate}); writing there could corrupt "
                f"that repository")
    for git_dir in git_dirs:
        fold = os.name == "nt" or \
            sys.platform.startswith("darwin")
        out_cmp = out_real.casefold() if fold else out_real
        git_cmp = git_dir.casefold() if fold else git_dir
        if out_cmp == git_cmp or \
                out_cmp.startswith(git_cmp + os.sep):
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
        warnings.extend(_tracked_output_warnings(output, repo))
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
    """Uncommitted/ignored .gitattributes (or info/attributes)
    can still influence dirty/binary detection via status;
    say so instead of silently changing the poster. (An
    uncommitted .mailmap no longer influences anything: only
    HEAD's committed blob is consulted, see _head_mailmap.)
    Checked by comparing blob hashes with --no-filters, never
    `git status` (which can run clean filters)."""
    warnings = []
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
    if not top and _git_ok(
            repo, "rev-parse",
            "--is-bare-repository") != "true":
        warnings.append(
            "could not verify uncommitted .gitattributes")
    if top:
        dirty = False
        pathspecs = [".gitattributes",
                     ":(glob)**/.gitattributes"]
        state, tracked = _git_query(top, "ls-files", "-s", "-z",
                                    "--", *pathspecs)
        unverified = state != "ok"
        entries = [e for e in (tracked or "").split("\x00") if e]
        if len(entries) > 40:
            # Checking every file costs two git calls each;
            # past the cap, say so instead of silently
            # trusting the unchecked remainder.
            unverified = True
        # Sparse-checkout / skip-worktree attrs files are
        # legitimately absent from the worktree.
        _state, verbose = _git_query(
            top, "ls-files", "-v", "-z", "--", *pathspecs)
        sparse = set()
        for rec in (verbose or "").split("\x00"):
            if len(rec) > 2 and rec[1] == " " and \
                    (rec[0] == "S" or rec[0].islower()):
                sparse.add(rec[2:])
        if tracked:
            for entry in entries[:40]:
                if "\t" not in entry:
                    continue
                meta, path = entry.split("\t", 1)
                if os.path.basename(path).casefold() != \
                        ".gitattributes":
                    continue
                head_blob = _git_ok(top, "rev-parse", "-q",
                                    "--verify", f"HEAD:{path}")
                full = os.path.join(top, path)
                try:
                    import stat as stat_mod
                    mode = os.lstat(full).st_mode
                    if stat_mod.S_ISLNK(mode):
                        # Committed symlink: HEAD blob is the
                        # link target text; same target = clean.
                        target = os.readlink(full).encode(
                            "utf-8", "surrogateescape")
                        algo = "sha256" if head_blob and \
                            len(head_blob) == 64 else "sha1"
                        digest = hashlib.new(
                            algo, b"blob " +
                            str(len(target)).encode() +
                            b"\x00" + target).hexdigest()
                        if digest != head_blob:
                            dirty = True
                        continue
                    if not stat_mod.S_ISREG(mode):
                        dirty = True
                        continue
                except OSError:
                    if path not in sparse:
                        dirty = True
                    continue
                current = _git_ok(
                    top, "hash-object", "--no-filters", "--",
                    path)
                if current != head_blob:
                    # CRLF worktree copy of an LF blob is
                    # clean under text conversion, not dirty.
                    try:
                        with open(full, "rb") as fh:
                            data = fh.read(1048576)
                    except OSError:
                        data = b""
                    normalized = data.replace(
                        b"\r\n", b"\n").replace(b"\r", b"\n")
                    algo = "sha256" if head_blob and \
                        len(head_blob) == 64 else "sha1"
                    digest = hashlib.new(
                        algo,
                        b"blob " + str(len(normalized)).encode()
                        + b"\x00" + normalized).hexdigest()
                    if digest != head_blob:
                        dirty = True
        for extra in (["--exclude-standard"],
                      ["--ignored", "--exclude-standard"]):
            state, untracked = _git_query(
                top, "ls-files", "--others", *extra,
                "-z", "--", *pathspecs)
            if state != "ok":
                unverified = True
                continue
            for path in (untracked or "").split("\x00"):
                if not path or os.path.basename(
                        path).casefold() != ".gitattributes":
                    continue
                try:
                    data = _read_regular_capped(
                        os.path.join(top, path))
                    if data is None:
                        dirty = True
                        continue
                    if not any(
                            line.strip() and not
                            line.strip().startswith("#")
                            for line in data.decode(
                                "utf-8", "ignore").splitlines()):
                        continue  # comment-only: inert
                except OSError:
                    pass
                if "--ignored" in extra and "/" in path:
                    # An ignored .gitattributes inside an
                    # ignored directory is never consulted;
                    # one in a tracked directory (or the
                    # root) is read by status despite being
                    # ignored, so it must not stay silent.
                    parent = path.rsplit("/", 1)[0]
                    state2, _o, rc = _git_query_rc(
                        top, "check-ignore", "-q", "--",
                        parent + "/")
                    if state2 == "ok":
                        continue
                    if rc != 1:
                        unverified = True
                dirty = True
        if dirty:
            warnings.append(
                "uncommitted or ignored .gitattributes may "
                "affect dirty/binary detection")
        elif unverified:
            warnings.append(
                "could not verify uncommitted .gitattributes "
                "(too many or query failed); dirty/binary "
                "detection may differ")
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
                 "affect binary/text detection"),
                (os.path.join("info", "exclude"),
                 ".git/info/exclude has patterns that may "
                 "hide untracked files")):
            try:
                path = os.path.join(git_dir, rel)
                if True:
                    # O_NONBLOCK + regular-file + size cap: a
                    # FIFO or huge info file must not hang
                    # the run; comment-only files are harmless.
                    fd = os.open(path, os.O_RDONLY
                                 | getattr(os, "O_NONBLOCK", 0))
                    try:
                        import stat as stat_mod
                        info = os.fstat(fd)
                        if not stat_mod.S_ISREG(info.st_mode) \
                                or info.st_size > 1048576:
                            if message not in warnings:
                                warnings.append(message)
                        else:
                            data = os.read(fd, 1048576)
                            text = data.decode(
                                "utf-8", "ignore")
                            if rel.endswith(
                                    os.path.join(
                                        "info", "attributes")):
                                # Only assignments that can
                                # change binary/text/diff/
                                # filter detection matter;
                                # linguist/export-ignore etc.
                                # are inert for the poster.
                                active = False
                                for line in text.splitlines():
                                    tokens = line.split()
                                    if len(tokens) < 2 or \
                                            tokens[0].startswith(
                                                "#"):
                                        continue
                                    for token in tokens[1:]:
                                        name = token.split(
                                            "=", 1)[0].lstrip(
                                                "-!")
                                        if name in (
                                                "binary", "text",
                                                "diff", "filter",
                                                "eol", "working-tree-encoding"):
                                            active = True
                            elif rel.endswith(os.path.join(
                                    "info", "exclude")):
                                # Warn only when a pattern
                                # actually hides a file now;
                                # *.swp with no .swp present
                                # hides nothing.
                                active = False
                                if top:
                                    state, ignored = \
                                        _git_query(
                                            top, "ls-files",
                                            "--others",
                                            "--ignored",
                                            "--exclude-standard",
                                            "-z")
                                    paths = [
                                        x for x in
                                        (ignored or "").split(
                                            "\x00") if x][:200]
                                    if state != "ok":
                                        active = True
                                    elif paths:
                                        _st, verdict, _rc = \
                                            _git_query_rc(
                                                top,
                                                "check-ignore",
                                                "-v", "--",
                                                *paths)
                                        active = bool(
                                            verdict and
                                            "info/exclude"
                                            in verdict.replace(
                                                "\\", "/"))
                            else:
                                active = any(
                                    line.strip() and not
                                    line.strip().startswith(
                                        ("#", "!"))
                                    for line in text
                                    .splitlines())
                            if active and \
                                    message not in warnings:
                                warnings.append(message)
                    finally:
                        os.close(fd)
            except OSError:
                pass
    return warnings


def _output_entry_excluded(entry_path, out_rels, root):
    """True when an untracked status entry is only the output
    file itself (idempotent rerun). A directory entry is
    excluded only when it is a plain directory containing
    nothing but the output file — an untracked nested
    repository (`?? inner/`) or a symlink directory
    (`?? dirlink`) is uncommitted work, not the poster."""
    for rel in out_rels:
        if entry_path == rel:
            return True
        if entry_path.endswith("/") and \
                rel.startswith(entry_path):
            directory = os.path.join(
                root, entry_path.rstrip("/"))
            if os.path.islink(directory) or \
                    os.path.lexists(os.path.join(
                        directory, ".git")):
                return False
            found = []
            try:
                for dirpath, dirnames, filenames in os.walk(
                        directory):
                    if len(found) > 1:
                        return False
                    for name in filenames:
                        full = os.path.join(dirpath, name)
                        if os.path.islink(full):
                            return False
                        found.append(os.path.relpath(
                            full, root).replace(os.sep, "/"))
                    for name in dirnames:
                        if os.path.islink(os.path.join(
                                dirpath, name)):
                            return False
            except OSError:
                return False
            return found == [rel]
    return False


def _submodule_dirty(top, _depth=0, output=None):
    """True/False/None/"skip": uncommitted changes inside
    initialized submodules, checked with each submodule's own
    filter drivers pinned (parent -c pins do not enumerate a
    submodule's config, so recursing status could execute a
    submodule clean filter). Skip-worktree bits alone are
    their own caveat ("skip"), not uncommitted work. The
    untracked output file inside a submodule is excluded
    (idempotent reruns)."""
    state, stage_out = _git_query(top, "ls-files", "-s", "-z")
    if state != "ok":
        return None
    gitlinks = []
    for rec in (stage_out or "").split("\x00"):
        if rec.startswith("160000 ") and "\t" in rec:
            gitlinks.append(rec.split("\t", 1)[1])
    unknown = False
    checked = 0
    for path in gitlinks:
        sub = os.path.join(top, path)
        if not _is_git_pointer(os.path.join(sub, ".git")):
            # Deinitialized (an empty/bogus `.git` entry does
            # not count), but leftover files inside are
            # uncommitted work git status cannot see.
            try:
                if os.path.isdir(sub) and any(
                        name != ".git"
                        for name in os.listdir(sub)):
                    return True
            except OSError:
                unknown = True
            continue
        checked += 1
        if checked > 20:
            # Only initialized submodules cost a status
            # query; any number of deinitialized ones above
            # stay cheap and caveat-free when empty.
            unknown = True
            continue
        state, out = _status_query(sub)
        if state == "huge":
            return True
        if state != "ok":
            unknown = True
        elif out:
            entries = [e for e in out.split("\x00") if e]
            if output:
                out_rels = set()
                for candidate in (
                        os.path.realpath(output),
                        os.path.abspath(output)):
                    try:
                        rel = os.path.relpath(
                            candidate, os.path.realpath(sub))
                    except ValueError:
                        continue
                    out_rels.add(rel.replace(os.sep, "/"))
                entries = [
                    e for e in entries
                    if e[:2] != "??" or not
                    _output_entry_excluded(e[3:], out_rels,
                                           sub)]
            if entries:
                return True
        skip_state = _skip_worktree_present(sub)
        if skip_state and unknown is not True:
            unknown = "skip"
        if skip_state is None and unknown is not True:
            unknown = True
        nested = _submodule_dirty(sub, _depth + 1,
                                  output=output) \
            if _depth < 5 else None
        if nested is True:
            return True
        if nested == "skip" and unknown is not True:
            unknown = "skip"
        if nested is None and unknown is not True:
            unknown = True
    if unknown == "skip":
        return "skip"
    return None if unknown else False


def _other_worktree_dirty(repo, output=None):
    """True/False/None: uncommitted changes in a *different*
    linked worktree. They are not on the poster either, and
    checking only this worktree silently missed them."""
    state, listing = _git_query(repo, "worktree", "list",
                                "--porcelain", "-z")
    if state != "ok":
        return None
    top = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or _worktree_guess(repo)
    paths, current = [], {}
    for field in listing.split("\x00") + [""]:
        if field.startswith("worktree "):
            if current:
                paths.append(current)
            current = {"path": field[9:]}
        elif field == "bare":
            current["bare"] = True
        elif field.startswith("prunable"):
            current["prunable"] = True
        elif field == "" and current:
            paths.append(current)
            current = {}
    checked = 0
    unknown = False
    for entry in paths:
        path = entry.get("path", "")
        if entry.get("bare") or not path:
            continue
        if entry.get("prunable"):
            # Files may remain with uncommitted work.
            try:
                if os.path.isdir(path) and os.listdir(path):
                    return True
            except OSError:
                return None
            continue
        if top and os.path.realpath(path) == \
                os.path.realpath(top):
            continue
        checked += 1
        if checked > 8:
            return None  # too many to verify: fail-closed
        state, out = _status_query(path)
        if state == "huge":
            return True
        if state != "ok":
            unknown = True
        elif out:
            entries = [e for e in out.split("\x00") if e]
            if output:
                out_rels = set()
                for candidate in (
                        os.path.realpath(output),
                        os.path.abspath(output)):
                    try:
                        rel = os.path.relpath(
                            candidate, os.path.realpath(path))
                    except ValueError:
                        continue
                    out_rels.add(rel.replace(os.sep, "/"))
                # Only the untracked output file itself is
                # excluded (idempotent reruns); a tracked
                # output that was already modified is real
                # uncommitted work and stays visible.
                entries = [
                    e for e in entries
                    if e[:2] != "??" or not
                    _output_entry_excluded(e[3:], out_rels,
                                           path)]
            if entries:
                return True
        sub_state = _submodule_dirty(path, output=output)
        if sub_state is True:
            return True
        if sub_state == "skip" and unknown is not True:
            unknown = "skip"
        if sub_state is None and unknown is not True:
            unknown = True
        skip = _skip_worktree_present(path)
        if skip and unknown is not True:
            # Skip bits alone are not dirt (sparse checkout);
            # report them as their own caveat via a sentinel.
            unknown = "skip"
        elif skip is None and unknown is not True:
            unknown = True
    if unknown == "skip":
        return "skip"
    return None if unknown else False


def _skip_worktree_present(repo):
    """True/False/None: assume-unchanged / skip-worktree bits
    hide uncommitted changes from `git status`. Scanned as a
    stream with early exit so a huge index is never buffered;
    chunks arrive via a queue so a hung git (FIFO, stuck FS)
    cannot block past the deadline in read1."""
    bare = _git_ok(repo, "rev-parse",
                   "--is-bare-repository") == "true"
    guess = _worktree_guess(repo)
    if bare and not guess:
        return False  # true bare: no worktree, no hidden work
    # ls-files is cwd-scoped: from a subdirectory it would
    # only scan that subtree and miss bits elsewhere.
    # `core.bare=true` hiding a real worktree still scans.
    repo = _git_ok(repo, "rev-parse", "--show-toplevel") \
        or guess or repo
    timeout = _query_timeout()
    if timeout is None:
        return None
    cmd = _git_cmd(repo, "ls-files", "-v", "-z")
    if bare and guess:
        cmd[cmd.index("-C") + 2:cmd.index("-C") + 2] = \
            ["--work-tree=" + guess]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, env=_git_env())
    except OSError:
        return None
    chunks = queue.Queue(maxsize=64)

    def drain():
        try:
            while True:
                chunk = proc.stdout.read1(65536) \
                    if hasattr(proc.stdout, "read1") \
                    else proc.stdout.read(65536)
                if not chunk:
                    break
                chunks.put(chunk)
        except (OSError, ValueError):
            pass
        finally:
            chunks.put(None)

    threading.Thread(target=drain, daemon=True).start()
    deadline = time.monotonic() + timeout
    scanned = 0
    carry = b""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or scanned > 64 * 1024 * 1024:
            proc.kill()
            proc.wait()
            return None
        try:
            chunk = chunks.get(timeout=remaining)
        except queue.Empty:
            proc.kill()
            proc.wait()
            return None
        if chunk is None:
            break
        scanned += len(chunk)
        parts = (carry + chunk).split(b"\x00")
        carry = parts.pop()
        for token in parts:
            if len(token) > 2 and token[1:2] == b" " and \
                    (97 <= token[0] <= 122
                     or token[0:1] == b"S"):
                proc.kill()
                proc.wait()
                return True
    try:
        proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return None
    return False if proc.returncode == 0 else None


def _notes_ref(repo):
    """Configured core.notesRef, the default namespace, or
    None when the config query itself fails."""
    state, out, rc = _git_query_rc(
        repo, "config", "--get", "core.notesRef")
    if state == "ok" and out:
        return out
    if state == "fail" and rc == 1:
        return "refs/notes/commits"
    return None


def _notes_present(repo):
    """True when git notes exist (they are not painted),
    including a custom core.notesRef outside refs/notes/."""
    state, out = _git_query(repo, "for-each-ref",
                            "--format=%(refname)",
                            "refs/notes/")
    if state != "ok":
        return None
    if out:
        # A notes ref pointing at an empty tree holds no
        # notes; only actual note entries are a caveat.
        unknown = False
        for ref in out.splitlines():
            state2, listing = _git_query(
                repo, "notes", "--ref", ref, "list")
            if state2 != "ok":
                unknown = True
            elif listing:
                return True
        return None if unknown else False
    git_dir = _git_ok(repo, "rev-parse", "--absolute-git-dir")
    if git_dir and os.path.exists(os.path.join(
            git_dir, "refs", "notes", "commits")):
        return None  # loose notes ref for-each-ref omitted
    custom = _notes_ref(repo)
    if custom is None:
        return None
    if custom.startswith("refs/notes/"):
        return False
    if not custom.startswith("refs/") or ".." in custom:
        return None
    state, _sha = _git_query(repo, "rev-parse", "--verify",
                             "-q", custom + "^{commit}")
    if state == "ok":
        state2, listing = _git_query(
            repo, "notes", "--ref", custom, "list")
        if state2 != "ok":
            return None
        return bool(listing)
    # Absent vs corrupt: ref listed but unverifiable = unknown.
    state2, out2 = _git_query(repo, "for-each-ref",
                              "--format=%(refname)", custom)
    if state2 != "ok" or (out2 and custom in out2.splitlines()):
        return None
    git_dir = _git_ok(repo, "rev-parse", "--absolute-git-dir")
    if git_dir and os.path.exists(
            os.path.join(git_dir, custom)):
        return None  # corrupt ref file for-each-ref omits
    return False


def _local_config_warnings(repo):
    """Repo-local config that can hide work from the poster:
    core.excludesFile (untracked files vanish), core.bare /
    core.worktree (the worktree itself vanishes or moves)
    set in the repository's own config. Global/system
    config is the user's trusted config, like any git
    command. A true bare repo and a separate-git-dir layout
    whose core.worktree matches the on-disk worktree are
    legitimate and stay caveat-free."""
    state, out, rc = _git_query_rc(
        repo, "config", "--local", "--get-regexp",
        r"^(core\.excludesfile|status\.ignoresubmodules|core\.filemode|core\.ignorecase|core\.bare|core\.worktree|core\.symlinks|core\.autocrlf|core\.eol)$")
    if state == "fail" and rc == 1:
        return []
    if state != "ok":
        return ["could not verify local git config that may "
                "hide untracked files"]
    risky = []
    guess = _worktree_guess(repo)
    def git_bool(value):
        # git boolean spellings: no value = true, empty =
        # false, any non-zero number = true.
        if value is None:
            return True
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "on"):
            return True
        if lowered in ("false", "no", "off", ""):
            return False
        try:
            return int(lowered) != 0
        except ValueError:
            return None
    for line in (out or "").splitlines():
        parts = line.split(None, 1)
        if not parts:
            continue
        key = parts[0].lower()
        value = parts[1].strip() if len(parts) > 1 else None
        if value is None:
            value = ""
            boolean = True
        else:
            boolean = git_bool(value)
        if key == "core.bare" and guess and boolean:
            risky.append(key)
        elif key == "core.worktree" and value and guess:
            configured = value
            if not os.path.isabs(configured):
                git_dir = _git_ok(
                    repo, "rev-parse", "--absolute-git-dir")
                base = git_dir or guess
                configured = os.path.normpath(
                    os.path.join(base, configured))
            if os.path.realpath(configured) != \
                    os.path.realpath(guess):
                risky.append(key)
        elif key == "core.excludesfile" and value:
            path = os.path.expanduser(value)
            if not os.path.isabs(path) and guess:
                path = os.path.join(guess, path)
            try:
                data = _read_regular_capped(path) or b""
                active = any(
                    line.strip() and not
                    line.strip().startswith(("#", "!"))
                    for line in data.decode(
                        "utf-8", "ignore").splitlines())
            except OSError:
                active = False  # missing file hides nothing
            if active:
                risky.append(key)
        elif key == "status.ignoresubmodules" and \
                value.lower() not in ("none", ""):
            risky.append(key)
        elif key == "core.symlinks" and os.name != "nt" and \
                boolean is False:
            risky.append(key)
        elif key == "core.filemode" and os.name != "nt" and \
                not sys.platform.startswith("darwin") and \
                boolean is False:
            # fileMode=false is the Windows default, not a
            # hiding trick there.
            risky.append(key)
        elif key == "core.ignorecase" and os.name != "nt" and \
                not sys.platform.startswith("darwin") and \
                boolean:
            risky.append(key)
        elif key == "core.autocrlf" and \
                value.lower() in ("true", "input", "yes",
                                  "on", "1"):
            risky.append(key)
        elif key == "core.eol" and value:
            risky.append(key)
    if risky:
        return ["repo-local " + "/".join(sorted(set(risky)))
                + " may hide uncommitted work"]
    return []


def _attr_lines(content):
    """Tokenized .gitattributes lines git would honour: a
    line with an invalid attribute name (e.g. a trailing
    `# comment`, which gitattributes does not support) is
    ignored by git entirely, so it is ignored here too."""
    lines = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        if all(re.fullmatch(
                r"[!-]?[A-Za-z0-9_][A-Za-z0-9_.-]*"
                r"(=[^\s]*)?", token)
               for token in tokens[1:]):
            lines.append(tokens)
    return lines


def _attrs_diff_disabled(content):
    """True when some pattern's final diff assignment is
    -diff (a later `diff`/`diff=<driver>` line for the same
    pattern overrides it)."""
    macros = set()
    lines = _attr_lines(content)
    for tokens in lines:
        if tokens[0].startswith("[attr]") and \
                "-diff" in tokens[1:]:
            macros.add(tokens[0][6:])
    final = {}
    for tokens in lines:
        if tokens[0].startswith("[attr]"):
            continue
        for token in tokens[1:]:
            if token == "-diff" or token in macros:
                final[tokens[0]] = "-diff"
            elif token in ("diff", "!diff") or \
                    token.startswith("diff="):
                final[tokens[0]] = token
    return "-diff" in final.values()


def _attrs_use_lfs(content):
    """True when a .gitattributes body really assigns
    filter=lfs (not a comment, and not overridden later for
    the same pattern by -filter / filter=<other>)."""
    macros = set()
    lines = _attr_lines(content)
    for tokens in lines:
        if tokens[0].startswith("[attr]") and \
                "filter=lfs" in tokens[1:]:
            macros.add(tokens[0][6:])
    final = {}  # pattern -> last filter assignment
    for tokens in lines:
        if tokens[0].startswith("[attr]"):
            continue
        for token in tokens[1:]:
            if token == "filter=lfs" or token in macros:
                final[tokens[0]] = "lfs"
            elif token in ("-filter", "!filter") or \
                    token.startswith("filter="):
                final[tokens[0]] = token
    return "lfs" in final.values()


def _lfs_configured(repo):
    """True when LFS is configured at HEAD or was configured
    historically, even if no matching file/pointer exists yet.
    LFS pointer files are small text blobs, so numstat counts
    their ~3 pointer lines instead of treating the file as
    binary — the poster must say so whenever the configuration
    is (or was) present, not only once a pointer is seen."""
    state, listing = _git_query(
        repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    if state != "ok":
        return None  # unknown, not "no LFS"
    if not listing:
        return False
    attrs = [path for path in listing.split("\x00")
             if os.path.basename(path) == ".gitattributes"]
    contents = []
    for path in attrs[:20]:
        state, content = _git_query(
            repo, "show", f"HEAD:{path}")
        if state != "ok":
            return None
        if content:
            contents.append(content)
    head_paths_all = [x for x in listing.split("\x00") if x]
    if head_paths_all and len(head_paths_all) <= 5000:
        # git's own precedence/macro expansion at HEAD:
        # a subdir -filter overrides only its subtree.
        state, verdict = _git_query(
            repo, "check-attr", "--source=HEAD", "-z",
            "filter", "--", *head_paths_all)
        if state == "ok" and verdict:
            fields = verdict.split("\x00")
            # -z format: path NUL attr NUL value NUL ...
            values = fields[2::3]
            if "lfs" in values:
                return True
            # No HEAD path currently resolves to filter=lfs
            # (e.g. *.bin configured before any .bin exists):
            # fall through — configuration alone still warns.
    if contents and _attrs_use_lfs("\n".join(contents)):
        return True
    if len(attrs) > 20:
        return None  # unchecked remainder: fail closed
    # LFS may have been configured historically and removed at
    # HEAD; pointer blobs in older commits still count as text.
    state, hits = _git_query(
        repo, "log", "--full-history", "--format=%H",
        "-S", "filter=lfs",
        "--no-ext-diff", "--no-textconv",
        "--", ":(top).gitattributes",
        ":(top,glob)**/.gitattributes")
    if state != "ok":
        return None
    hit_list = (hits or "").splitlines()
    if len(hit_list) > 20:
        # Verify the newest 20; older unchecked versions make
        # a negative answer untrustworthy (handled below).
        pass
    for sha in hit_list[:20]:
        state, listing = _git_query(
            repo, "ls-tree", "-r", "--name-only", "-z", sha)
        if state != "ok":
            return None
        for path in (listing or "").split("\x00"):
            if os.path.basename(path) != ".gitattributes":
                continue
            state, content = _git_query(
                repo, "show", f"{sha}:{path}")
            if state == "ok" and content and \
                    _attrs_use_lfs(content):
                # Historical configuration warns even with no
                # pointer blob: older counts may be pointers.
                return True
    return None if len(hit_list) > 20 else False


def _diff_disabled_configured(repo):
    """True when HEAD's .gitattributes assign `-diff` (directly
    or via a macro) as some pattern's final diff assignment.
    Such files show as `- -` in numstat like binary files,
    but they may be plain text — calling them "binary" on
    the poster would be a mislabel. None when the attributes
    cannot be fully checked."""
    state, listing = _git_query(
        repo, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    if state != "ok":
        return None
    attrs = [path for path in (listing or "").split("\x00")
             if os.path.basename(path) == ".gitattributes"]
    if len(attrs) > 20:
        return None
    head_paths = [x for x in (listing or "").split("\x00")
                  if x]
    if head_paths and len(head_paths) <= 5000:
        state, verdict = _git_query(
            repo, "check-attr", "--source=HEAD", "-z",
            "diff", "--", *head_paths)
        if state == "ok" and verdict:
            values = verdict.split("\x00")[2::3]
            if "unset" in values:
                return True
            if values:
                return False
    for path in attrs:
        state, content = _git_query(
            repo, "show", f"HEAD:{path}")
        if state != "ok":
            return None
        if content and _attrs_diff_disabled(content):
            return True
    return False


def _sanitize_terminal(text):
    """Git stderr is untrusted text; strip ANSI escapes and
    control characters before printing it to the terminal."""
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?", "",
                  text)  # OSC (hyperlinks, title setting)
    text = re.sub(r"\x1b[PX^_][^\x1b]*(?:\x1b\\)?", "", text)
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"\x1b.", "", text)
    text = _BIDI.sub("", text)
    text = "".join(
        ch for ch in text
        if ch in "\u200c\u200d"
        or unicodedata.category(ch) != "Cf")
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", text)


def main(argv=None):
    _DEADLINE[0] = time.monotonic() + 180
    _QUERY_CACHE.clear()
    _CACHE_ON[0] = True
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
    ap.add_argument("--year", type=int, metavar="YYYY",
                    help="only paint commits whose UTC author "
                         "date falls in this year")
    ap.add_argument("--theme", choices=["dark", "light"],
                    default="dark",
                    help="poster theme (default: dark)")
    ap.add_argument("--wrapped", action="store_true",
                    help="year-in-review poster: twelve monthly "
                         "buckets for one year (default: the "
                         "current UTC year; combine with "
                         "--year YYYY for another year)")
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
    if args.year is not None and not 1 <= args.year <= 9999:
        ap.error("--year must be between 1 and 9999")
    if args.wrapped and args.year is None:
        # Author dates are bucketed in UTC, so the default
        # wrapped year is the current UTC year too.
        args.year = datetime.datetime.now(
            datetime.timezone.utc).year
    if args.title:
        # Bound argv work: the poster shows at most 44 columns.
        args.title = args.title[:1000]
    repo = args.repo or "."
    if args.output != "-" and not args.output.lower() \
            .endswith(".svg"):
        print("repofresco: warning: output does not end in "
              ".svg; the poster is SVG regardless of the "
              "file name", file=sys.stderr)
    try:
        _preflight_special_files("." if args.demo else repo)
        for warning in _check_output(
                args.output, "." if args.demo else repo):
            print("repofresco: warning: "
                  + _sanitize_terminal(warning),
                  file=sys.stderr)
    except RepoFrescoError as exc:
        print("repofresco: error: "
              + _sanitize_terminal(str(exc)), file=sys.stderr)
        return 2

    notes = []
    try:
        if args.demo:
            demo = demo_commits()
            if args.year is not None:
                demo = [c for c in demo
                        if c["date"].year == args.year]
                if not demo:
                    raise RepoFrescoError(
                        f"no demo commits in {args.year} "
                        f"(demo data covers 2025; "
                        f"try --year 2025)")
                notes.append(
                    f"{args.year} wrapped "
                    f"(synthetic demo data)" if args.wrapped
                    else f"year {args.year} only "
                         f"(synthetic demo data)")
            if args.year is None:
                notes.append("synthetic demo data")
            stats = compute_stats(
                demo,
                wrapped_year=args.year if args.wrapped else None)
            title = (args.title or "").strip()
            if not _clean(title).strip():
                title = "demo-repository"
        else:
            def progress(n):
                if sys.stderr.isatty():
                    print(f"\rrepofresco: read {n:,} commits…",
                          end="", file=sys.stderr)
            stats = read_stats(repo, progress=progress,
                               year=args.year,
                               wrapped=args.wrapped)
            if sys.stderr.isatty() and stats["total"] >= 50000:
                print("\r" + " " * 40 + "\r", end="",
                      file=sys.stderr)
            title = (args.title or "").strip()
            if not _clean(title).strip():
                title = repo_title(repo)
            if args.year is not None:
                notes.append(
                    f"{args.year} wrapped (UTC author dates)"
                    if args.wrapped else
                    f"year {args.year} only (UTC author dates)")
            shallow = stats.get("shallow")
            if shallow is None:
                notes.append("could not verify shallow status; "
                             "history may be truncated")
                print("repofresco: warning: could not verify "
                      "whether this is a shallow clone; the "
                      "poster may cover truncated history",
                      file=sys.stderr)
            if shallow:
                notes.append("shallow clone — history truncated")
                print("repofresco: warning: shallow clone; the "
                      "poster only covers the fetched history "
                      "and excludes the boundary commit's file "
                      "counts (`git fetch --unshallow` for the "
                      "full story)", file=sys.stderr)
            outside = other_ref_commits(repo)
            if outside is None:
                notes.append(
                    "HEAD history only — could not verify "
                    "other refs/worktrees/pseudo-refs")
                print("repofresco: warning: could not verify "
                      "commits on other branches/tags/remotes/"
                      "worktrees/custom/pseudo-refs; the poster covers "
                      "HEAD history only", file=sys.stderr)
            elif outside:
                noun = "commit" if outside == 1 else "commits"
                notes.append(
                    f"HEAD history only — {outside:,} {noun} on "
                    f"other refs/worktrees/pseudo-refs not included")
                verb = "is" if outside == 1 else "are"
                print(f"repofresco: warning: {outside:,} "
                      f"{noun} on other branches/tags/remotes/"
                      f"worktrees/custom/pseudo-refs {verb} not "
                      f"reachable from HEAD and not on the "
                      f"poster", file=sys.stderr)
            abbrev = _git_ok(repo, "rev-parse", "--abbrev-ref",
                             "HEAD")
            if abbrev == "HEAD":
                notes.append("detached HEAD")
                print("repofresco: warning: detached HEAD; "
                      "the poster covers this commit's history",
                      file=sys.stderr)
            elif abbrev is None:
                notes.append("could not verify detached HEAD")
                print("repofresco: warning: could not verify "
                      "whether HEAD is detached",
                      file=sys.stderr)
            top = _git_ok(repo, "rev-parse",
                          "--show-toplevel") \
                or _worktree_guess(repo)
            if not top and _git_ok(
                    repo, "rev-parse",
                    "--is-bare-repository") != "true":
                notes.append(
                    "could not verify uncommitted changes")
                print("repofresco: warning: could not verify "
                      "uncommitted changes; the poster covers "
                      "HEAD history only", file=sys.stderr)
            if top:
                state, dirty_out = _status_query(top)
                if state == "huge":
                    # Over 4 MiB of porcelain output is itself
                    # proof of uncommitted changes; it must
                    # never read as a clean tree.
                    notes.append(
                        "uncommitted changes not included "
                        "(too many to list)")
                    print("repofresco: warning: very many "
                          "uncommitted changes are not on the "
                          "poster (HEAD history only)",
                          file=sys.stderr)
                elif state != "ok":
                    notes.append(
                        "could not verify uncommitted changes")
                    print("repofresco: warning: could not "
                          "verify uncommitted changes; the "
                          "poster covers HEAD history only",
                          file=sys.stderr)
                elif True:
                    tokens = [e for e in
                              dirty_out.split("\x00") if e]
                    entries, i = [], 0
                    while i < len(tokens):
                        entry = tokens[i]
                        i += 1
                        if len(entry) > 3 and \
                                ("R" in entry[:2]
                                 or "C" in entry[:2]):
                            i += 1  # orig path token follows
                        entries.append(entry)
                    out_rel = None
                    try:
                        out_rel = os.path.relpath(
                            os.path.realpath(args.output),
                            os.path.realpath(top))
                    except ValueError:
                        pass
                    # Porcelain paths use "/"; relpath uses
                    # os.sep (Windows "\\"). Compare both the
                    # resolved output and the as-written path
                    # (a symlink inside the repo pointing out
                    # still shows as an untracked symlink).
                    out_rels = set()
                    for candidate in (
                            os.path.realpath(args.output),
                            os.path.abspath(args.output)):
                        try:
                            rel = os.path.relpath(
                                candidate, os.path.realpath(top))
                        except ValueError:
                            continue
                        out_rels.add(rel.replace(os.sep, "/"))
                    def is_output(entry):
                        return _output_entry_excluded(
                            entry[3:], out_rels, top)
                    # Only the untracked output itself is
                    # excluded; a tracked output already
                    # modified is uncommitted work.
                    entries = [e for e in entries
                               if e[:2] != "??"
                               or not is_output(e)]
                    # A deinitialized submodule reports dirty
                    # in the parent though nothing is
                    # uncommitted; drop those entries. One
                    # ls-files for the whole index (capped),
                    # not one call per entry.
                    state2, stage_out = _git_query(
                        top, "ls-files", "-s", "-z")
                    gitlinks = set()
                    if state2 == "ok" and stage_out:
                        for rec in stage_out.split("\x00"):
                            if rec.startswith("160000 ") \
                                    and "\t" in rec:
                                gitlinks.add(
                                    rec.split("\t", 1)[1])
                    entries = [
                        e for e in entries
                        if not (e[:2] == " M"
                                and e[3:] in gitlinks and not
                                _is_git_pointer(os.path.join(
                                    top, e[3:], ".git")))]
                    sub_dirty = _submodule_dirty(
                        top, output=args.output)
                    if sub_dirty is True:
                        entries = entries or ["submodule"]
                    elif sub_dirty == "skip":
                        notes.append(
                            "assume-unchanged/skip-worktree "
                            "bits in a submodule may hide "
                            "changes")
                        print("repofresco: warning: "
                              "assume-unchanged/skip-worktree "
                              "bits in a submodule may hide "
                              "uncommitted changes",
                              file=sys.stderr)
                    elif sub_dirty is None:
                        notes.append(
                            "could not verify submodule "
                            "uncommitted changes")
                        print("repofresco: warning: could not "
                              "verify submodule uncommitted "
                              "changes", file=sys.stderr)
                    if entries:
                        notes.append(
                            "uncommitted changes not included")
                        print("repofresco: warning: "
                              "uncommitted changes are not "
                              "on the poster (HEAD history "
                              "only)", file=sys.stderr)
            other_dirty = _other_worktree_dirty(repo,
                                                args.output)
            if other_dirty == "skip":
                notes.append(
                    "assume-unchanged/skip-worktree bits in "
                    "another worktree may hide changes")
                print("repofresco: warning: "
                      "assume-unchanged/skip-worktree bits in "
                      "another worktree may hide uncommitted "
                      "changes", file=sys.stderr)
            elif other_dirty is None:
                notes.append(
                    "could not verify other worktrees' "
                    "uncommitted changes")
                print("repofresco: warning: could not verify "
                      "uncommitted changes in other worktrees",
                      file=sys.stderr)
            elif other_dirty:
                notes.append(
                    "uncommitted changes in another worktree "
                    "not included")
                print("repofresco: warning: uncommitted "
                      "changes in another worktree are not on "
                      "the poster", file=sys.stderr)
            skip = _skip_worktree_present(repo)
            if skip is None:
                notes.append(
                    "could not verify assume-unchanged/"
                    "skip-worktree bits")
                print("repofresco: warning: could not verify "
                      "assume-unchanged/skip-worktree bits; "
                      "hidden uncommitted changes may exist",
                      file=sys.stderr)
            if skip:
                notes.append(
                    "assume-unchanged/skip-worktree files may "
                    "hide uncommitted changes")
                print("repofresco: warning: "
                      "assume-unchanged/skip-worktree bits are "
                      "set; uncommitted changes to those files "
                      "are hidden from git status and not on "
                      "the poster", file=sys.stderr)
            notes_state = _notes_present(repo)
            if notes_state is None:
                notes.append("could not verify git notes")
                print("repofresco: warning: could not verify "
                      "git notes", file=sys.stderr)
            if notes_state:
                notes.append("git notes not included")
                print("repofresco: warning: git notes exist "
                      "and are not on the poster",
                      file=sys.stderr)
            stash = stash_present(repo)
            if stash is None:
                notes.append("could not verify stash")
                print("repofresco: warning: could not verify "
                      "whether a stash exists; the poster "
                      "covers HEAD history only",
                      file=sys.stderr)
            elif stash:
                notes.append("stash not included")
                print("repofresco: warning: a stash exists and "
                      "is not on the poster (HEAD history only)",
                      file=sys.stderr)
            roots = root_commit_count(repo)
            if roots is None:
                notes.append("could not verify root-commit "
                             "count")
                print("repofresco: warning: could not verify "
                      "root-commit count", file=sys.stderr)
            if roots is not None and roots > 1:
                notes.append(f"{roots} root commits "
                             f"(merged orphan histories)")
                print(f"repofresco: warning: HEAD history has "
                      f"{roots} root commits (merged orphan "
                      f"histories)", file=sys.stderr)
            lfs = _lfs_configured(repo)
            if lfs is None:
                notes.append("could not verify Git LFS "
                             "configuration")
                print("repofresco: warning: could not verify "
                      "Git LFS configuration; LFS pointer "
                      "lines may be counted as text",
                      file=sys.stderr)
            if lfs:
                notes.append(
                    "Git LFS files count as pointer text "
                    "(~3 lines), not binary")
                print("repofresco: warning: Git LFS is "
                      "configured; LFS files count as pointer "
                      "text (~3 lines) with hotspot touches, "
                      "not as binary files", file=sys.stderr)
            if stats.get("clamped_dates"):
                n = stats["clamped_dates"]
                noun = "date" if n == 1 else "dates"
                notes.append(
                    f"{n:,} author {noun} clamped to "
                    f"0001–9999")
                print(f"repofresco: warning: {n:,} author "
                      f"{noun} outside 0001–9999 "
                      f"{'was' if n == 1 else 'were'} clamped "
                      f"for display", file=sys.stderr)
            if stats.get("counts_capped"):
                notes.append(
                    "author/file/day counts capped "
                    "(lower bounds)")
                print("repofresco: warning: distinct "
                      "author/file/day counts hit their caps; "
                      "totals are lower bounds",
                      file=sys.stderr)
            for warning in _dirty_config_warnings(repo) + \
                    _local_config_warnings(repo):
                notes.append(warning)
                print("repofresco: warning: "
                      + _sanitize_terminal(warning),
                      file=sys.stderr)
            git_warnings = stats.get("git_warnings", [])
            if git_warnings:
                notes.append(
                    f"{len(git_warnings)} git warning(s) — "
                    f"see stderr")
            for warning in git_warnings[:3]:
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
            if stats["binary_touches"]:
                diff_off = _diff_disabled_configured(repo)
                kind = "binary or -diff" if diff_off \
                    else "binary"
                if diff_off is None:
                    notes.append(
                        "could not verify -diff attributes; "
                        "some binary-labelled files may be "
                        "-diff text")
                noun = "touch" if stats["binary_touches"] == 1 \
                    else "touches"
                verb = "counts" if stats["binary_touches"] == 1 \
                    else "count"
                if stats["added"] or stats["deleted"]:
                    notes.append(
                        f"{stats['binary_touches']:,} {kind} "
                        f"file {noun} {verb} as hotspots "
                        f"with 0 lines")
                    print(f"repofresco: warning: "
                          f"{stats['binary_touches']:,} {kind} "
                          f"file {noun} {verb} as hotspots "
                          f"with 0 lines", file=sys.stderr)
                else:
                    notes.append(
                        f"{kind} files count as hotspots "
                        f"with 0 lines")
                    print(f"repofresco: warning: only {kind} "
                          f"file changes found; LINES shows "
                          f"+0 / \u22120 because {kind} files "
                          f"have no line counts",
                          file=sys.stderr)
            if stats["non_utf8_labels"]:
                notes.append("some names are not valid UTF-8 "
                             "(shown as �)")
                print("repofresco: warning: some author/file "
                      "names are not valid UTF-8; they are "
                      "counted distinctly but shown with � on "
                      "the poster", file=sys.stderr)
    except RepoFrescoError as exc:
        print("repofresco: error: "
              + _sanitize_terminal(str(exc)), file=sys.stderr)
        return 2

    # Re-check right before writing: the output path may have
    # been swapped (symlink retargeted) while history was read.
    try:
        _check_output(args.output, "." if args.demo else repo)
    except RepoFrescoError as exc:
        print("repofresco: error: "
              + _sanitize_terminal(str(exc)), file=sys.stderr)
        return 2
    svg = render_svg(title, stats,
                     note="; ".join(notes) or None,
                     theme=args.theme)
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
                    fh.flush()
                    os.fsync(fh.fileno())
                if os.path.exists(target):
                    os.chmod(tmp_path,
                             os.stat(target).st_mode & 0o777)
                else:
                    umask = os.umask(0)
                    os.umask(umask)
                    os.chmod(tmp_path, 0o666 & ~umask)
                os.replace(tmp_path, target)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as exc:
            why = _output_error(args.output, exc)
            print("repofresco: error: cannot write "
                  + _sanitize_terminal(args.output)
                  + f": {why}", file=sys.stderr)
            return 2
        noun = "commit" if stats["total"] == 1 else "commits"
        print(f"wrote {_sanitize_terminal(args.output)} "
              f"({stats['total']} {noun}, "
              f"{len(svg.encode())} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
