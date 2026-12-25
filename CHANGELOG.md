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

