# RepoFresco

**Your repo's history, painted as a poster.** Point it at a local git
repository and it renders a single 1200×630 SVG banner with the
project's rhythm, its authors, its file hotspots, and its busiest day.

![RepoFresco demo poster, rendered from synthetic sample data](examples/demo.svg)

*The poster above is synthetic demo data, not a real repository.
Reproduce it byte-for-byte with
`python3 repofresco.py --demo -o examples/demo.svg`.*

![Animated demo: the synthetic poster in the dark theme fading
to the light theme](examples/demo.gif)

![RepoFresco's own repository history, painted by RepoFresco itself
(real data, not synthetic)](examples/self.svg)

*The poster above is real dogfood output: this repository painted
by itself on 2026-12-26 (`python3 repofresco.py . -o
examples/self.svg`). It is a snapshot — the numbers move as the
repository grows, and it is regenerated at release time, not on
every commit.*

[![CI](https://github.com/nowpa/repofresco/actions/workflows/ci.yml/badge.svg)](https://github.com/nowpa/repofresco/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nowpa/repofresco)](https://github.com/nowpa/repofresco/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/nowpa/repofresco/badge)](https://scorecard.dev/viewer/?uri=github.com/nowpa/repofresco)

Zero dependencies: Python 3.9+ standard library plus the `git` binary
you already have. No network, no telemetry. It reads a local
repository with read-only git queries (`log`, `rev-parse`,
`rev-list`, `ls-files`, `ls-tree`, `show`, `cat-file`,
`for-each-ref`, `worktree list`, `status` with repo-local
filter drivers pinned off, `config` reads, `hash-object`,
`check-ignore`, `notes list`), never modifies the repository's history or
working tree, and writes only the output file you name (via a
temporary file in the same directory, atomically replaced) —
which it overwrites if it already exists (and warns first if that
file is tracked by git — in this worktree, another linked
worktree, or a submodule — or is a symlink; FIFO/device outputs
and trailing-slash paths are refused). A partial clone is never lazy-fetched: if objects are
missing, it errors and tells you instead of using the network.

> GitHub social previews only accept PNG/JPG/GIF uploads (1280×640
> recommended), so the SVG cannot be uploaded there directly.
> Convert it first, e.g. `rsvg-convert -w 1280 -h 640 poster.svg -o
> poster.png` (librsvg) or open it in a browser/Inkscape and export
> PNG. The SVG embeds directly in READMEs and web pages as-is.

## See it in 10 seconds

```bash
git clone https://github.com/nowpa/repofresco.git
cd repofresco
python3 repofresco.py --demo -o poster.svg   # synthetic sample data
python3 repofresco.py ~/code/my-project -o my-project.svg
```

(On Windows, use `py repofresco.py ...` — `python3` there often
opens the Microsoft Store instead of running Python.)

Open the SVG in any browser, or embed it in a README. The
poster shows author names, file paths, and dates from the
repository — check it before publishing a poster of a private
repository:

```markdown
![my-project history](my-project.svg)
```

### One file, no clone

RepoFresco is a single Python file. Download just it from a release
tag and run it, copy it into your own repository, or put it on your
`PATH`:

```bash
curl -LO https://raw.githubusercontent.com/nowpa/repofresco/v0.1.1/repofresco.py
python3 repofresco.py ~/code/my-project -o my-project.svg
# optional, long-term use:
install -m 755 repofresco.py ~/.local/bin/repofresco
repofresco ~/code/my-project -o my-project.svg
```

### In GitHub Actions

The tree carries a composite `action.yml`, usable by git ref
until a Marketplace listing is decided (listing copy and the
maintainer checklist are prepared in
[docs/marketplace.md](docs/marketplace.md); not listed yet, and
no listing is claimed). Note the pin below
is a `main` commit containing unreleased work, not the
v0.1.1 release, and it lags current `main`: it predates the
`python-executable` input, the `poster` output, and audit
rounds 9-12, so do not rely on those through this pin. It is
repointed at a CI-verified commit at the next release (the
release workflow rejects a pin more than 5 commits behind
the tagged tree):

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
  with:
    fetch-depth: 0  # full history, or the poster is shallow
- uses: nowpa/repofresco@5862d1f3d05bd99632ebba31de950020b3c39573 # pin a full SHA
  with:
    output: poster.svg
    theme: light
```

### Release zip, checksum, attestation

Each [release](https://github.com/nowpa/repofresco/releases) ships a
zip of the tagged tree plus its SHA-256. Verify before trusting it:

```bash
# replace X.Y.Z with the release version
sha256sum -c repofresco-X.Y.Z.zip.sha256        # Linux
shasum -a 256 -c repofresco-X.Y.Z.zip.sha256    # macOS
# Windows PowerShell: Get-FileHash repofresco-X.Y.Z.zip -Algorithm SHA256
gh attestation verify repofresco-X.Y.Z.zip --repo nowpa/repofresco
unzip repofresco-X.Y.Z.zip
python3 repofresco-X.Y.Z/repofresco.py --demo -o poster.svg
```

## Usage

```bash
python3 repofresco.py [REPO] [-o OUTPUT] [--title NAME] [--demo]
                       [--year YYYY] [--theme dark|light] [--wrapped]
python3 repofresco.py --version
```

| Option | Meaning |
|---|---|
| `REPO` | Path to a git repository (default: current directory). Paints HEAD's history; see limitations |
| `-o, --output` | Output SVG path (default `repofresco.svg`; `-` for stdout) |
| `--title` | Poster title (default: the repository's name — also from a subdirectory, a linked worktree, the `.git` directory, or a bare clone) |
| `--demo` | Render deterministic synthetic data instead of a repo (takes no `REPO` argument) |
| `--year YYYY` | Only paint commits whose UTC author date falls in that year (evil-merge extras follow their merge commit); the poster is labelled "year YYYY only" |
| `--theme` | `dark` (default) or `light` poster palette |
| `--wrapped` | Year-in-review poster: twelve monthly buckets (empty months kept visible), busiest month, segmented accent strip. Defaults to the current UTC year; combine with `--year YYYY` for another year |
| `--version` | Print the version and exit |

Year-end, one command:

```bash
python3 repofresco.py ~/code/my-project --wrapped -o wrapped.svg
python3 repofresco.py ~/code/my-project --wrapped --year 2025 -o wrapped-2025.svg
```

`--wrapped` paints only that year's commits (UTC author dates,
same counting rules as `--year`) and labels the poster
"YYYY WRAPPED". A year with no commits is an error naming the
next step, not an empty poster.

A value starting with `-` needs the `=` form: `--title=-foo`,
`--output=-x.svg`.

Exit code is `0` on success and `2` with a plain-language message
(and the next step to try) for, among others: a missing path, an
empty or `-` REPO, a file passed as the repository, a
non-repository, a repository with no commits yet, an unborn HEAD, a
deinitialized submodule, a partial clone with missing objects, a
repository git refuses (dubious ownership), an unwritable or
non-regular output path, `--demo` combined with a `REPO`, an unknown
flag, a missing `git` binary, or a history that takes over 180
seconds to read (one budget for the whole run).

## What's on the poster

- **Headline numbers** — commits, authors, active days, longest
  daily streak, lines added/deleted
- **Rhythm** — commits per week (per month, then per year or
  grouped years, as the span grows; `--wrapped` always shows the
  year's twelve months), empty periods kept visible so
  gaps tell their story. Each bar carries a `<title>` with its
  bucket start and count, shown on hover when the SVG is
  opened directly in a browser or inlined in a page — not when
  it is embedded as an image, as in a GitHub README (external
  images there also pass through GitHub's camo proxy), where
  the poster is a static picture. One outlier timestamp (an
  imported 1970 commit, a clock-skewed far-future date) widens
  the buckets instead of stretching the chart into hundreds of
  invisible bars
- **Authors** — top 6 by commit count (labelled with the total
  when there are more)
- **File hotspots** — the 3 most-touched files (labelled with the
  total file count when there are more)
- **Milestones** — busiest day, earliest and latest author date
  (`--wrapped`: busiest day and busiest month instead)

## How the numbers are counted

- **Scope:** commits reachable from HEAD only. Commits that exist
  only on other branches, tags, remote-tracking branches, other
  worktrees' HEADs, custom refs (`refs/pull/*`, `refs/backup/*`,
  …), or the stash are not painted; RepoFresco warns and labels
  the poster when it finds any — and when the check itself fails
  or its answer is too large to trust, it labels the poster
  "could not verify" instead of silently claiming completeness
  (the same fail-closed rule covers shallow status, the stash,
  and uncommitted changes, including in other worktrees and
  behind assume-unchanged/skip-worktree bits). Git notes and
  reflog entries are not painted (notes are labelled when
  present). Replace refs and grafts are ignored — the raw
  objects are painted, not the replaced view. Multiple root
  commits (merged orphan histories) are labelled.
- **Dates** are author dates (not committer dates), bucketed by
  UTC calendar day, so earliest/latest/active-days/streak/rhythm
  can differ by a day from the author's local date. Busiest-day
  ties go to the earliest day; top-author/hotspot ties keep the
  order first seen walking newest-first.
- **Authors** are identified by (name, email) after `.mailmap`
  rewriting (only HEAD's committed `.mailmap` is consulted; an
  uncommitted or ignored worktree copy cannot rename anyone)
  and NFC normalization, so the same person under
  two names or emails counts twice unless a `.mailmap` merges
  them, and two people sharing a name count separately.
  Emails are lowercased for identity, so case variants of one
  address merge. `Co-authored-by:` trailers are not counted. Bot authors
  (dependabot[bot], renovate, …) count like any author.
- **Lines** are `git log --numstat` added/deleted. Binary files
  (per HEAD's `.gitattributes`), `-diff` files (labelled as
  such, not silently called binary), and gitlinks count as hotspot
  touches with 0 lines. A clean merge adds no lines on top of the
  branch commits; an "evil merge" (extra edits in the resolution)
  counts its combined-diff lines and files. A gitlink↔file
  typechange counts the file side's lines; a pure submodule
  pointer bump counts as a hotspot touch with 0 lines. Git LFS
  pointer files are small text blobs, so they count as ~3
  pointer lines (labelled when LFS is or was configured,
  even before any matching file exists), not as binary.
  Generated, vendored,
  and lock files are counted like any other file — nothing is
  excluded by `.gitattributes` linguist markers. A mode-only
  change still counts as touching the file.
- **Hotspots** count each file at most once per commit. Renames
  are followed to the final name, so a rename chain is one
  hotspot; a name later reused by an unrelated file (deleted
  then recreated, or reused as another rename's target) is a
  separate generation, hash-disambiguated on the poster.
  Rename detection is git's at a 50% similarity threshold
  (`diff.renameLimit=1000`): a rename edited below 50%
  similarity counts as a delete plus an add (two hotspots),
  and with over ~1,000 rename candidates in one commit git
  may only detect exact renames. Copies are not followed (the
  source keeps its own history, and the copy's lines count as
  added). The denominator is files *ever touched*, including
  deleted ones. Paths are
  counted exactly as stored, so NFC and NFD spellings of a path
  are two files. Top-6/top-3 ties at the cutoff keep the order
  first seen walking newest-first, so a tied entry just past the
  cutoff is omitted.
- **Shallow clones:** the poster is labelled "history truncated",
  and the boundary commit's file/line counts are excluded (git
  would diff it against the empty tree and inflate the numbers);
  the commit itself still counts.

## How it compares

Checked 2026-12-26 against the projects people usually reach for
(GitHub stars that day: github-readme-stats 79,843; metrics
17,567; Gource 13,255; git-stats 6,595; gitinspector 2,524;
GitHub Stats Extended 1,901; GitHubPoster 1,865; RepoFresco 0 — see
[docs/release-ledger.md](docs/release-ledger.md) for the
promotion baseline). This is a selection, not an exhaustive
survey; [lowlighter/metrics](https://github.com/lowlighter/metrics)
is the other big neighbour — a GitHub Action that renders
profile/repository metric cards and infographics from the
GitHub API, where RepoFresco is offline and local-only:

| | RepoFresco | [Gource](https://github.com/acaudwell/Gource) | [gitinspector](https://github.com/ejwa/gitinspector) | [git-stats](https://github.com/IonicaBizau/git-stats) | [github-readme-stats](https://github.com/anuraghazra/github-readme-stats) | [metrics](https://github.com/lowlighter/metrics) |
|---|---|---|---|---|---|---|
| Output | one static 1200×630 SVG poster | real-time OpenGL animation of the tree growing (video needs PPM output + ffmpeg) | statistical report (text/HTML/XML/JSON) | terminal contribution calendar and author charts | dynamic SVG stat cards | SVG metric cards/infographics |
| Input | any local git repo, incl. private/bare (complete history; partial clones must be fetched first) | local repo (git, SVN, Hg, Bzr) or log file | local repo | local repo, tracked via a post-commit hook data store | GitHub account via API | GitHub account/repo via API |
| Install | one Python file, zero dependencies | native binary + OpenGL (ffmpeg only to record) | Debian `apt`, npm/`npx`, Docker, or source | npm package + git hook setup | hosted service / self-hosted server / GitHub Action | GitHub Action (Docker) |
| Network | none, ever | none | none for text/JSON; default HTML loads external jQuery (use `htmlembedded` for offline) | none | required (GitHub API) | required (GitHub API) |
| Best at | a shareable banner for a README | watching a project grow over time | deep per-author statistics | a local contributions calendar in your terminal | always-fresh profile cards | rich profile dashboards |

Honest trade-offs: RepoFresco is a snapshot, not a movie (Gource)
or a full HTML report ([GitStats](https://github.com/shenxianpeng/GitStats),
102 stars, pip-installed static HTML/JSON with its own Action;
its `--wrapped` is one static year poster, not a share-card
suite), an audit (gitinspector), a calendar (git-stats), and it never
updates itself. github-readme-stats does update itself; its
public instance only sees public data and is best-effort, while
self-hosting or its GitHub Action with your own token can include
private repositories — at the cost of running that machinery.
Note the upstream github-readme-stats repository states it is no
longer maintained and points to a maintained fork,
[GitHub Stats Extended](https://github.com/stats-organization/github-stats-extended).
Two closer poster neighbours: [GitHubPoster](https://github.com/yihong0618/GitHubPoster)
(1,865 stars) makes SVG activity posters from many services
(GitHub/GitLab/Strava/…) via their APIs, and
[CommitMotion](https://commitmotion.com/) is a hosted service
that turns a public repository URL — or, for private repos, an
uploaded extract file — into many visualizations including a
printable poster. RepoFresco's difference is narrower and
local: one offline SVG from a repository already on your disk,
nothing uploaded.
If you want one file you can embed anywhere, generated offline
from a repo only you can see, that is the niche RepoFresco fills.

## Known limitations

Honest list, not fine print:

- Local repositories only — no GitHub API, no stars/issues/PRs.
  (That's also why it works offline and on private code.)
- HEAD's history only (see counting rules above); check out the
  branch you want painted.
- Dates are author dates in UTC, as described above. A future
  author date (clock skew, crafted history) is painted as-is and
  warned about, not corrected.
- One fixed 1200×630 layout (the `--wrapped` variant changes the
  rhythm to twelve months on the same canvas) with a dark
  (default) or light theme
  (`--theme light`); there is no PNG export. Convert the SVG
  externally for PNG (see the social-preview note at the top).
  A ready-made 1280×640 social preview is at
  `examples/social-preview.png` for the repository Settings
  upload (GitHub has no API for that upload), and
  `examples/demo.gif` shows the dark/light demo posters
  (regenerate with `examples/make_demo_gif.py`; it needs
  librsvg + Pillow and is not part of the zero-dependency
  CLI, but the committed GIF's format is guarded in CI).
- Very large histories are streamed and aggregated, so memory
  grows with distinct authors/files/days, not with commit count;
  the whole run gets 180 seconds before giving up, with a
  progress counter on a terminal. Author/file labels longer than
  256 characters are stored truncated with an ordinal suffix, and
  distinct author/file counting caps at 200,000 each (totals
  then read as lower bounds, labelled on the poster).
- Author dates outside the year range 0001–9999 (imported or
  crafted histories) are clamped to that range instead of
  dropping the commit, so the poster never claims a repository
  with commits is empty; clamped dates are labelled, and they
  can still set the earliest/latest/busiest-day figures.
- A shallow clone only contains part of the history: RepoFresco
  warns on stderr and labels the poster "history truncated"
  (`git fetch --unshallow` first for a complete poster). A
  partial (blobless/treeless) clone with missing objects is an
  error, never a silent fetch — fetch the missing history
  yourself (a full clone is the reliable way) and retry. Bare
  repositories work; an unborn HEAD (fresh orphan branch) is
  reported as such, not as an empty repository.
- Non-UTF-8 author/file names are counted distinctly but shown
  with `�` on the poster, with a warning.
- An uncommitted or ignored `.mailmap` cannot influence names
  (only HEAD's committed blob counts). An uncommitted or
  ignored `.gitattributes` can still influence dirty/binary
  detection through `git status`; RepoFresco warns when it
  sees one, and refuses FIFO/device config files instead of
  blocking on them. Repo-local `core.bare`/`core.worktree`
  hiding the worktree is likewise labelled. `GIT_*`
  environment variables are scrubbed and the repository-config
  settings that affect numbers or run commands are pinned
  (signature display, external diff/textconv, credential and
  transport protocols, rename detection, mailmap/attributes
  sources, encoding, color, trace2, commit-graph). Your own
  global/system git config remains trusted, as with any git
  command.
- The CI matrix covers Ubuntu, Windows, and macOS with Python
  3.9 and 3.12 (plus 3.13 on Ubuntu); a release is only tagged
  after the exact tagged commit is green on all of them.
  `git` 2.40+ is recommended (older
  git may read binary/text attributes from the worktree instead
  of HEAD's tree).

## Development

```bash
python3 -m unittest discover -s tests   # 97 tests
python3 repofresco.py --demo -o poster.svg
```

`main` may contain unreleased work: `--version` then reports a
`.dev0` version, and [CHANGELOG.md](CHANGELOG.md) lists it under
`## Unreleased`. The latest release is what the Release badge
above shows.

## Community

- [Documentation index](docs/release-ledger.md) — release
  ledger, promotion baseline, and rules applicability
- [Changelog](CHANGELOG.md) — what changed, per release
- [Contributing](CONTRIBUTING.md) — tests, claims discipline,
  release process
- [Support](SUPPORT.md) — where to ask questions and report bugs
- [Security](SECURITY.md) — private vulnerability reporting
- [Code of conduct](CODE_OF_CONDUCT.md)
- [Accessibility](ACCESSIBILITY.md)
- [繁體中文摘要](README.zh-TW.md)

## License

MIT — see [LICENSE](LICENSE).
