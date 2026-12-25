# Changelog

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
  once, and long CJK labels truncate by display width. 17 tests.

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

25 tests.
