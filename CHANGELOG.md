# Changelog

## Unreleased

- Added an original `docs/social-preview.png` (1280x640) for the
  repository social preview, a real dogfood poster
  (`examples/self.svg`, this repository painted by itself on
  2026-12-26; snapshot, regenerated at release), Marketplace
  listing preparation (`docs/marketplace.md`; prepared, not
  listed), and an OpenSSF Scorecard workflow
  (`.github/workflows/scorecard.yml`, SHA-pinned, publishes
  results; first published run completed 2026-12-26, badge
  in README).
  Traditional Chinese README now embeds the demo GIF and the
  self poster with alt text and synthetic-vs-real captions.

Trust-boundary and counting-honesty hardening from twelve
audit rounds, plus `--year`/`--theme`/`--wrapped`. Numbers on some posters will
differ from 0.1.1 — each change below says why. This will be
**0.2.0** (features + counting/layout changes, pre-1.0 minor),
not 0.1.2; see docs/release-ledger.md.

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
  `.mailmap` is the only mailmap consulted
  (uncommitted/ignored copies are inert), and uncommitted or
  ignored `.gitattributes` warn instead of silently applying.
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
  an ordinal suffix, and panels say "top 6 of N" / "top 3 of N
  files" when truncated. Shallow boundary commits no longer
  inflate LINES/hotspots with a whole-tree diff.
- **Streaming aggregation:** history is parsed and counted as
  it streams; memory grows with distinct authors/files/days,
  not commit count, with a progress counter on a terminal.
  Oversized labels are bounded with an ordinal suffix.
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
  extras registered at the merge's position in history (a
  resolution rename is not followed as lineage: combined diff
  shows it as add+delete, indistinguishable from an unrelated
  pair, so old/new stay separate hotspots) and
  deleted-line semantics (`-+`/`+-` lines survive in the result
  and do not count as deleted); rename-swap lineage; author
  whitespace/invisible variants merge, invisible-only names show
  as `(unknown)`; Hangul jamo grapheme clusters; output refused
  inside any real `.git` directory (bare/separate/hardlink
  included) with atomic temp-file replace; Windows cross-drive
  paths no longer traceback; `color.*`, `log.diffMerges`,
  `log.showRoot`, diff algorithm, trace2, commit-graph, and
  submodule settings pinned; `--topo-order` for deterministic
  rename lineage; dirty `.gitattributes` checked by blob
  hash instead of `git status` (no clean-filter execution)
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

- **Rounds 5–6 (A/B/C audits):** rename-target reuse is a
  separate lineage generation (deleted-then-recreated and
  renamed-away-then-reused names no longer merge; copies are
  not followed); scope checks fail closed — custom refs
  (`refs/pull/*`, `refs/backup/*`) are enumerated, and a
  failed/oversized shallow/stash/dirty/other-refs query labels
  the poster "could not verify" instead of reading as clean
  (a >4 MiB status is proof of dirt, not cleanliness); caveats
  moved from the 9pt-squeezed subtitle to a 13pt footer (up to
  three lines) and into `<desc>` with `aria-labelledby`;
  `--year YYYY` paints one UTC author year and `--theme light`
  adds a light palette; Git LFS pointers, clamped author
  dates, multiple roots, git notes, other-worktree dirt, and
  assume-unchanged/skip-worktree hiding are labelled; a stash
  ref pointing at HEAD no longer warns; gitlink↔file
  typechanges count the file side's lines; aux git queries are
  output-capped while streaming (no unbounded buffering),
  diff-driver pinning is capped instead of blowing argv,
  log-stream stdin is DEVNULL and stderr is capped, distinct
  author/file counting caps at 200,000 with a lower-bound
  label, terminal output strips OSC/bidi injection from
  crafted paths, and the whole run shares one 180-second
  budget (docs previously said 120). Docs/CI: competitor star
  counts and promotion baseline recorded, demo GIF,
  `action.yml`, Scorecard blocked by the Actions
  allowlist (recorded in the ledger), `security.txt` moved to
  `.well-known/`, CITATION version/date.

- **Rounds 7–9:** pseudo-refs (FETCH_HEAD, AUTO_MERGE, …)
  enumerated; demo poster labelled synthetic; skip-worktree
  scanned from the repo root; historical Git LFS detected;
  corrupt stash refs read as unknown, not clean; untracked
  files cannot hide behind the output directory; `git status`
  runs with filter drivers pinned to `cat` (a clean filter
  must never execute during a read-only run) and its leading
  status column preserved; submodule dirt is no longer
  ignored; detached/dirty/config checks fail closed with
  caveats; custom `core.notesRef` honoured; repo-local
  excludes config warned about; other-worktree skip bits are
  their own caveat; environment passed to git is an allowlist.

- **Round 10:** a clean repository carries zero caveats
  (value-aware local-config warnings, comment-only
  info/exclude ignored, platform-default fileMode/ignoreCase
  not flagged on Windows); notes fail closed on corrupt
  custom refs; submodule dirt is checked recursively with
  each submodule's filters pinned; info/exclude cannot hang
  the run (FIFO/size guards); output is fsynced.

- **Round 11 (A/B/C audits):** an ignored/uncommitted
  `.mailmap` can no longer silently rename authors (only
  HEAD's committed blob counts; FIFO config files are refused
  instead of hanging), repo-local `core.bare`/`core.worktree`
  can no longer hide dirty work, output overwriting a tracked
  file in another worktree or a submodule warns first (and
  `-o file.svg/` is refused (and `-o .GIT` on
  case-insensitive filesystems) while an ordinary
  `.git` file and a dangling symlink still work), an evil
  merge's gitlink bump counts 0 lines and its newline-named
  files keep their hotspot/lines, clamped evil-merge extras
  no longer leak into `--year 9999`, rename/rename DAG
  ancestor touches credit the name that survives at HEAD, a
  deinitialized submodule with a tab in its path or an empty
  `.git` entry no longer silently paints the parent, `-diff`
  files are labelled instead of called binary, `<desc>`
  caveats are no longer truncated, shell suggestions are
  quoted, and per-commit path lists share a byte budget.
  Output into a nested/unrelated repository warns about
  its tracked files and no longer swallows the nested
  repo's uncommitted warning; other worktrees' pseudo-refs
  (MERGE_HEAD etc.) are enumerated; FIFO git-dir files are
  refused before any git call; a committed symlink
  `.mailmap` resolves to its target; `core.symlinks=false`
  is labelled. Clean-side counterparts: submodule skip-worktree bits,
  trusted global clean filters, shallow merge boundaries,
  tracked fake-git fixtures, CRLF/sparse `.gitattributes`,
  overridden LFS, empty notes, and comment-only info files
  no longer produce false caveats. Earlier in this release:
  `..foo` paths, deinitialized/prunable leftover files,
  `.git` pointer output refusal, and a yank procedure. Docs: demo
  GIF regeneration script + format guard, competitor table
  refreshed (gitinspector 2,524; GitHubPoster and CommitMotion
  added as direct neighbours).

- **Round 12:** CI rename/`.GIT` fixes and output/pseudo-ref/
  FIFO honesty; Git LFS labelling restored to configured-or-
  historical semantics — `filter=lfs` in HEAD or any earlier
  `.gitattributes` warns even before a matching file or pointer
  blob exists (an earlier Round-12 draft required a pointer and
  broke CI), while inert `info/attributes`/`info/exclude`
  patterns still do not caveat. Docs: the README Action pin's
  lag is disclosed, and the release guard now also rejects a
  pin >5 commits behind the tag and stale pre-release prose
  (`will be`/`Next release`/unreleased-work wording).

- **`--wrapped` year-in-review poster** (friend review,
  year-end): twelve monthly buckets for one calendar year with
  empty months kept visible, month labels, busiest month, and a
  segmented accent strip, on the same 1200×630 canvas and
  counting rules as `--year`. Defaults to the current UTC year;
  `--wrapped --year YYYY` paints another year; a year with no
  commits errors with the next step instead of an empty poster.
  The composite Action gains a matching `wrapped` input. Docs:
  the rhythm hover claim is corrected — bar `<title>` tooltips
  show when the SVG is opened directly or inlined, not when it
  is embedded as an image in a GitHub README (camo proxy).

97 tests.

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
