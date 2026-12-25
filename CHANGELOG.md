# Changelog

## Unreleased

Trust-boundary and counting-honesty hardening from four audit
rounds. Numbers on some posters will differ from 0.1.1 — each
change below says why.

- **Never fetches, never redirected.** `GIT_*` environment
  variables are scrubbed (a stray `GIT_DIR` silently painted a
  different repository than the argument), lazy fetching is
  disabled (a partial clone used to fetch missing objects over
  the network and write them into `.git`; now it errors with the
  next step), replace refs are ignored, and git settings that
  run commands or change numbers are pinned
  (`log.showSignature`, external diff/textconv, credential
  helpers, transport protocols, `diff.renames`, mailmap and
  attributes sources, output encoding). HEAD's committed
  `.mailmap`/`.gitattributes` win over dirty worktree copies,
  with a warning when uncommitted versions may still apply.
- **HEAD scope is labelled.** Commits only on other branches,
  tags, remote-tracking branches, or the stash were silently
  omitted; now RepoFresco warns and labels the poster. A
  deinitialized submodule no longer silently paints its parent,
  and a linked worktree is titled with the main repository's
  name. Bare repositories with an unborn HEAD get a
  `symbolic-ref` hint instead of "check out a branch".
- **Merge counting fixed.** A clean merge adds no lines on top
  of the branch commits; an "evil merge" counts its
  combined-diff lines/files. (An intermediate `--cc --numstat`
  approach double-counted merged branches and swallowed the
  commit after a merge; it never shipped.)
- **Dates are author dates in UTC.** Bucketing by author-local
  date could invert earliest/latest across time zones; the
  poster now says "earliest/latest author date (UTC)" and warns
  about future author dates. Busiest-day ties go to the
  earliest day.
- **Authors are (name, email)** after `.mailmap` and NFC
  normalization: same-named different people are separate
  (disambiguated on the poster), NFC/NFD spellings merge, and
  invisible format characters do not create phantom authors.
  Non-UTF-8 names stay distinct instead of collapsing into one
  `�` identity, and are warned about.
- **Rename chains are one hotspot** (a -> b -> c credits c),
  hotspot labels keep their tail and colliding truncations get
  a hash suffix, and panels say "top 6 of N" / "top 3 of N
  files" when truncated. Shallow boundary commits no longer
  inflate LINES/hotspots with a whole-tree diff.
- **Streaming aggregation:** history is parsed and counted as
  it streams; memory grows with distinct authors/files/days,
  not commit count, with a progress counter on a terminal.
  Oversized labels are bounded with a hash suffix.
- **Output safety:** FIFO/device outputs are refused instead of
  blocking or silently discarding, symlink and tracked-file
  overwrites warn first, output is byte-identical on Windows
  (no CRLF translation), and write errors name the actual
  missing directory/component. Empty/`-` REPO and dash-leading
  values (`--title=-foo`) get explicit hints.
- **Poster polish:** grapheme-safe truncation (ZWJ emoji, skin
  tones, flags are never sliced), font-shrink instead of
  `textLength` so renderers that ignore it cannot overflow,
  `<desc>` for screen readers, no float-noise coordinates,
  correct singular/plural.
- **Rounds 3–4:** grafts ignored like replace refs; evil-merge
  rename lineage (AA+DD pairing, registered at the merge's
  position in history so recreated files keep their touches) and
  deleted-line semantics (`-+`/`+-` lines survive in the result
  and do not count as deleted); rename-swap lineage; author
  whitespace/invisible variants merge, invisible-only names show
  as `(unknown)`; Hangul jamo grapheme clusters; output refused
  inside any real `.git` directory (bare/separate/hardlink
  included) with atomic temp-file replace; Windows cross-drive
  paths no longer traceback; `color.*`, `log.diffMerges`,
  `log.showRoot`, diff algorithm, trace2, commit-graph, and
  submodule settings pinned; `--topo-order` for deterministic
  rename lineage; dirty `.mailmap`/`.gitattributes` checked by
  blob hash instead of `git status` (no clean-filter execution)
  and labelled on the poster; git warnings surfaced, sanitized,
  and capped.
- **Docs/CI:** honest competitor table (github-readme-stats
  private data via self-hosting/token, its unmaintained status
  and successor, Gource/gitinspector/git-stats corrections),
  social-preview PNG conversion path, single-file and
  release-zip/checksum/attestation install paths, counting
  rules, community links, issue forms, versioned labels, and
  macOS + Python 3.13 in the CI matrix with strict demo
  byte-comparison.

56 tests.

Deferred/N/A under the expanded release rules, with reasons:
JSON schema (no JSON output), telemetry opt-in (no telemetry),
network backoff (no network), dry-run/undo (single output file,
atomic replace, overwrite warnings), config precedence/log
levels (no config file; flags only), currency (no money),
browser/mobile/print (static SVG), cache invalidation (no
cache), concurrency lock (atomic replace; last writer wins),
fuzz/mutation/coverage gates and backup-restore drill
(post-release hardening queue), promotion baseline (recorded
at release time, not in-repo).

## 0.1.1 — 2026-12-25

Hostile-history hardening, found by probing the poster with
crafted repositories:

- History is now read with `git log -z` (NUL-separated fields and
  raw paths) instead of control-character separators plus rename
  guessing. A file literally named `a => b.txt` or
  `dir/{old => new}/f` was hotspot-credited under a mangled name;
  an author name containing `\x1f` dropped the commit entirely
  (a one-commit repo then falsely reported "no commits yet");
  a subject containing `\x1e` silently lost the commit's files.
  Real renames still credit the new path, and tab/newline/quote/
  CJK filenames survive byte-for-byte.
- Author dates outside 0001–9999 are clamped instead of dropping
  the commit; a year-10000-only repository no longer claims to
  have no commits.
- A non-UTF-8 `--title` (lone surrogate via argv) crashed with a
  traceback; it now renders with the replacement character. Bidi
  override characters in titles/authors are stripped so poster
  text cannot be visually reordered (ZWJ emoji and ZWNJ names
  are untouched), and combining marks no longer count double
  when truncating labels.
- The LINES card shrinks its font instead of truncating digits
  (`+20,987,654,130 /…` hid the deleted count), and wide titles
  or labels are squeezed to their panel instead of overflowing
  the poster. Short labels render exactly as before.

33 tests.

## 0.1.0 — 2026-12-25

First public release.

- Long and outlier histories no longer break the rhythm chart:
  buckets widen from weekly to monthly to yearly (then grouped
  years, capped near 120 bars) as the span grows, so one imported
  1970 commit or clock-skewed far-future date cannot stretch the
  chart into hundreds of invisible bars — and a year-9999 author
  date no longer crashes with `OverflowError`. Author names now
  respect `.mailmap`, so a renamed maintainer is not counted as
  two people.

- First-contact fixes: the poster title is now the repository's
  name even when run from a subdirectory, pointed at the `.git`
  directory, or at a bare clone (was "src" / ".git" / "myproj.git");
  `--demo` combined with a `REPO` is an error instead of silently
  rendering synthetic data; abbreviated flags no longer silently
  work and a typo'd flag suggests the intended one; a whitespace
  `--title` falls back to the default; path and output errors say
  what to do next instead of printing raw errno text; git's
  "dubious ownership" refusal is reported as such with the
  `safe.directory` fix instead of "not a git repository".

- Non-ASCII filenames and authors render correctly: git is run
  with `core.quotepath=false` and its C-quoted paths (tab, quote,
  octal escapes) are unquoted, output is decoded as UTF-8
  regardless of the console locale, control characters can no
  longer produce invalid XML, the poster title is escaped exactly
  once, and long CJK labels truncate by display width
  (17 tests at that stage).

- Shallow clones are detected: a stderr warning plus a "history
  truncated" label on the poster, instead of silently presenting
  partial history as complete. An unborn HEAD (orphan branch) in a
  repository that has commits on other branches now says so instead
  of claiming the repository is empty.

- Initial MVP: zero-dependency CLI that reads a local git history
  (`git log --numstat`) and renders a 1200×630 SVG poster — headline
  stats, weekly/monthly commit rhythm, top authors, file hotspots,
  busiest day. `--demo` renders deterministic synthetic data.
  Friendly exit-2 errors for missing paths, non-repositories, and
  empty repositories.

25 tests in the release.

