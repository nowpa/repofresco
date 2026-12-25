# RepoFresco

**Your repo's history, painted as a poster.** Point it at a local git
repository and it renders a single 1200×630 SVG — the size social
previews and README banners want — with the project's rhythm, its
authors, its file hotspots, and its busiest day.

![RepoFresco demo poster](examples/demo.svg)

[![CI](https://github.com/nowpa/repofresco/actions/workflows/ci.yml/badge.svg)](https://github.com/nowpa/repofresco/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/nowpa/repofresco)](https://github.com/nowpa/repofresco/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Zero dependencies: Python 3.9+ standard library plus the `git` binary
you already have. No network, no telemetry, read-only — it runs
`git log` and writes one SVG file.

## See it in 10 seconds

```bash
git clone https://github.com/nowpa/repofresco.git
cd repofresco
python3 repofresco.py --demo -o poster.svg   # synthetic sample data
python3 repofresco.py ~/code/my-project -o my-project.svg
```

(On Windows, use `py repofresco.py ...` — `python3` there often
opens the Microsoft Store instead of running Python.)

Open the SVG in any browser, or embed it in a README:

```markdown
![my-project history](my-project.svg)
```

## Usage

```bash
python3 repofresco.py [REPO] [-o OUTPUT] [--title NAME] [--demo]
```

| Option | Meaning |
|---|---|
| `REPO` | Path to a git repository (default: current directory) |
| `-o, --output` | Output SVG path (default `repofresco.svg`; `-` for stdout) |
| `--title` | Poster title (default: the repository's name, even when run from a subdirectory or pointed at a bare clone) |
| `--demo` | Render deterministic synthetic data instead of a repo (takes no `REPO` argument) |

Exit code is `0` on success and `2` with a plain-language message
(and the next step to try) for a missing path, a file passed as the
repository, a non-repository, a repository with no commits yet, an
unwritable output path, or `--demo` combined with a `REPO`.

## What's on the poster

- **Headline numbers** — commits, authors, active days, longest
  daily streak, lines added/deleted
- **Rhythm** — commits per week (per month, then per year or
  grouped years, as the span grows), empty periods kept visible so
  gaps tell their story; hovering a bar shows its date and count.
  One outlier timestamp (an imported 1970 commit, a clock-skewed
  far-future date) widens the buckets instead of stretching the
  chart into hundreds of invisible bars
- **Authors** — top 6 by commit count
- **File hotspots** — the 3 most-touched files
- **Milestones** — busiest day, first and latest commit

## How it compares

Checked 2026-12-25 against the projects people usually reach for:

| | RepoFresco | [Gource](https://github.com/acaudwell/Gource) | [gitinspector](https://github.com/ejwa/gitinspector) | [github-readme-stats](https://github.com/anuraghazra/github-readme-stats) |
|---|---|---|---|---|
| Output | one static 1200×630 SVG poster | animated video of the tree growing | statistical report (text/HTML/XML/JSON) | dynamic SVG stat cards |
| Input | any local git repo, incl. private/bare | local repo (or log file) | local repo | GitHub account via API |
| Install | one Python file, zero dependencies | native binary + OpenGL/ffmpeg to record | Python package | hosted service / self-hosted server |
| Network | none, ever | none | none | required (GitHub API) |
| Best at | a shareable banner for a README or social preview | watching a project grow over time | deep per-author statistics | always-fresh profile cards |

Honest trade-offs: RepoFresco is a snapshot, not a movie (Gource) or
an audit (gitinspector), and it never updates itself
(github-readme-stats does, at the cost of sending your stats through
a service and only seeing public GitHub data). If you want one file
you can embed anywhere, generated offline from a repo only you can
see, that is the niche this fills.

## Known limitations

Honest list, not fine print:

- Local repositories only — no GitHub API, no stars/issues/PRs.
  (That's also why it works offline and on private code.)
- Author identity is the git author name after `.mailmap`
  rewriting; the same person committing under two names counts
  twice unless a `.mailmap` merges them.
- Merge commits contribute no file changes (git's default
  `--numstat` behaviour), so hotspots reflect non-merge work.
- One fixed dark theme and layout for now; themes and PNG export
  are on the roadmap.
- Very large histories are read in full; `git log` is given 120
  seconds before giving up.
- Author dates outside the year range 0001–9999 (imported or
  crafted histories) are clamped to that range instead of
  dropping the commit, so the poster never claims a repository
  with commits is empty.
- A shallow clone only contains part of the history: RepoFresco
  warns on stderr and labels the poster "history truncated" rather
  than presenting it as the whole story (`git fetch --unshallow`
  first for a complete poster). Bare repositories work; an unborn
  HEAD (fresh orphan branch) is reported as such, not as an empty
  repository.

## Development

```bash
python3 -m unittest discover -s tests   # 33 tests
```

## License

MIT — see [LICENSE](LICENSE).
