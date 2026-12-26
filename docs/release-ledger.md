# Release ledger

Maintainer bookkeeping, kept in the repo so the numbers behind
promotion and release decisions are auditable.

## Promotion baseline

Recorded 2026-12-25, refreshed 2026-12-26 (gitinspector
2,525 -> 2,524; GitHubPoster 1,865 and hosted CommitMotion
added as direct neighbours in the README), before the next
release; re-record again on the release day:

| Metric | RepoFresco | Neighbours (stars, same day) |
|---|---|---|
| Stars / forks / watchers | 0 / 0 / 0 | github-readme-stats 79,843 · metrics 17,567 · Gource 13,255 · git-stats 6,595 · gitinspector 2,524 · GitHub Stats Extended 1,901 · GitHubPoster 1,865 |

North-star metric: posters embedded in other repositories'
READMEs. Re-record at each release; do not promote on
unrecorded numbers.

## Version decision

Next release is **0.2.0**, not 0.1.2: it adds user-facing
features (`--year`, `--theme`, `--wrapped`), changes poster layout (caveat
footer), and changes counting on some posters (rename
generations, custom refs, fail-closed scope). Pre-1.0 semver:
minor bump for features/behaviour changes, patch for fixes
only. `__version__` on `main` reads `0.2.0.dev0` until the
release day, when the bump touches six places together:
(1) `repofresco.py` `__version__`, (2) `CHANGELOG.md`
heading/date, (3) README test count + single-file curl pin,
(4) the bug-report form placeholder, (5) `CITATION.cff`
version/date-released, and (6) the README Action example pin,
updated to the release tag's commit SHA in a follow-up commit
(the release workflow guards that it is a full SHA, an
ancestor, and at most 5 commits behind the tagged tree; the
pin in the tagged tree itself is the previous verified
commit). The bump also rewrites the pre-release prose the
six places do not cover — README's unreleased-work pin note,
CHANGELOG's "This will be **0.2.0**", and this ledger's
"Next release is **0.2.0**" — and the release workflow
rejects the tag if any of that wording survives.
Until that day the six intentionally read as the latest
release (0.1.1 / dev0), not as a half-bumped 0.2.0. Release
date is the coordinator's call (one project per day across
the queue); no tag is pushed before that date is assigned,
and tagging waits for exact-HEAD CI 7/7 + CodeQL green
(cancelled/queued is not green: run 51852573592 attempt 8
ended failure with both macOS jobs cancelled after queueing,
5/7 success, CodeQL green — that HEAD was not tagged).

## Rules applicability (156-rule ledger, summary)

The full rule list lives with the maintainer; this is the
per-project applicability record. Enterprise controls
(SOC 2/ISO 27001, GDPR/CCPA, penetration testing, bug bounty,
SLA/SLO, on-call, DR, multi-region, vendor risk, procurement,
background checks, data residency, HSM key rotation, audit-log
retention, insurance) are **not enabled**: no hosted service,
no paid or enterprise customers, no user data leaves the
machine (the tool is offline). Revisit if that changes.
Hosted-service rules (status page, incident severity,
telemetry opt-in, analytics privacy, API quotas, network
backoff) are N/A for the same reason. Everything that applies
to a public single-file CLI — name/trademark checks, license
scan, secret scanning, pinned CI actions, SBOM/provenance via
release attestation, reproducible zip + SHA-256, exit-code
contract (0/2), deterministic output, atomic writes, path
safety, accessibility statement, `security.txt`, CITATION,
social preview, zh-TW summary, examples in CI — is either in
the tree or recorded as a dated queue item in the changelog.
OpenSSF Scorecard: the workflow was tried and removed while
this repository's Actions policy allowed only GitHub-owned
actions. On 2026-12-26 the maintainer allowlisted
`ossf/scorecard-action@*` (the single pattern exception, SHA
pinning still required) and `.github/workflows/scorecard.yml`
was added back (pushes to `main`, weekly,
branch-protection-rule changes, publishes results). The first
published run completed 2026-12-26 and the README badge shows
the live published score; CodeQL + dependency review remain
the other automated supply-chain checks. Deferred with reasons:
PyPI/Homebrew/Docker packaging and a
published GitHub Action (account/commercial decisions for the
maintainer; `action.yml` in the tree is usable via a git ref
in the meantime, and Marketplace listing copy plus the
maintainer checklist are prepared in `docs/marketplace.md` —
prepared, not listed), Discussions/Sponsor (enable when there are
users), fuzz/mutation/coverage gates (post-release hardening).

Branch protection note: 7 required checks, strict, linear
history, force-push/deletion blocked, conversation resolution
required; `enforce_admins` is off and PR review is not
required because this is a single-maintainer repository where
the maintainer is the only writer — the discipline substitute
is waiting for exact-HEAD CI green before tagging, recorded
here so the setting is a decision, not an oversight. On
2026-12-26 the three checks that had `app_id: null`
(windows 3.9, macos 3.9/3.12) were bound to the GitHub
Actions app (`app_id: 15368`) like the other four, verified
via the protection API, so a status reported by another app
cannot satisfy them.

## 24-item queue mapping (RepoFresco share)

Done in tree: CITATION, .well-known/security.txt,
ACCESSIBILITY, social-preview PNG 1280x640 (upload pending
manual Settings step — GitHub has no API for it; the file is
guarded in tests), demo GIF (25 frames, 640x336; format
guarded in tests, regeneration script
`examples/make_demo_gif.py` in tree under the repo MIT
license, maintainer-only librsvg+Pillow, included in the
release zip like other examples), zh-TW README, promotion
baseline above, examples in CI, composite action.yml,
labels synced with `.github/labels.yml` (17 labels).
Deferred with reasons above: PyPI/uvx, Homebrew/Docker, MCP,
VS Code extension, Discussions, documentation site,
Sponsor/FUNDING, web scanner/paid/enterprise SLA — account or
commercial decisions for the maintainer. Other projects'
queue items (CapOrClean SARIF etc.) live in their ledgers.

CodeQL evidence: default setup (no workflow file in tree);
exact-HEAD runs are visible via `gh run list` (e.g. run
51852573186 success on fcfd32b, alerts 0). Dependabot:
alerts 0, PRs 0 at last check; dependency-review is
configured PR-only and has never run (0 PRs); whether it
passes is unverified until a real PR triggers it, recorded
here rather than forced with a fake PR. The 156-rule and 24-item lists live with the
maintainer; this ledger records applicability and deferrals
per category, not a 156-line restatement, so the summary
cannot drift from the source list.

## Friend-review queue (deduplicated, post-0.2.0 unless noted)

Near: per-stage budget/--fast, truncation caveats (partly
done), co-author counting, bot exclusion, tz/date-mode,
hotspot churn, action outputs/python-executable (done),
XML fuzzing, theme auto/high-contrast, JSON/Markdown output,
log-scale rhythm, version single-source-of-truth (with the
Action-pin sixth sync item), README layering, path/compare
views, bus factor. Long-term / maintainer decision: SLSA L3,
Marketplace
listing, PNG export (zero-dependency conflict) — recorded,
not stuffed into 0.2.0.

Post-0.2.0 queue additions: --since/--until, --anonymize/mask/watermark (threat model first), north-star measurement.

Friend-review queue additions (2026-12-26, deduplicated
against the items above; generic truncation caveats and
deferred PyPI packaging already recorded, not repeated):
`--exclude-author` (exclude-author; semantics vs co-author
counting and bot exclusion above to be defined first);
SVG a11y automated assertions as a CI gate (SVG a11y
自動斷言 CI gate: title/desc/role and contrast assertions
run in CI, not manual-only checks); quantified truncation
caveat (截斷 caveat 量化: state omitted counts/share and
the affected scope in the caveat itself, beyond the partly
done generic caveat); thin packaging evaluation — PEP 723
(PEP723) inline metadata and/or pyproject — weighed
against the single-file promise, distinct from the
deferred full PyPI/Homebrew/Docker packaging decision.

Performance note: local runs remain under 20-line
contention (single CLI invocations ~10s locally vs seconds
in CI; CI ubuntu 10-20s, windows 53-79s on earlier runs);
a quiet-machine re-measure is still owed before freeze and
is recorded as open, not estimated.

- Name/trademark/license record (2026-12-26): RepoFresco
  name collision search found no same-name GitHub repo or
  package at first release; MIT LICENSE attributed to
  nowpa. Re-verify on release day.
- Repository features (2026-12-26, live API): Wiki,
  Projects, and Discussions are disabled (recorded
  decision: README/docs in-tree, Issues only). Secret
  scanning + push protection + Dependabot security updates
  enabled; secret-scanning validity checks and
  non-provider patterns remain disabled — an enable PATCH
  on 2026-12-26 did not take effect (plan/permission),
  recorded rather than claimed.

- CI evidence distinction (2026-12-26): run 51870693916
  (HEAD 4ecc42d) had real test failures on Ubuntu/Windows
  (rename-chain + .GIT) with macOS jobs still queued —
  distinct from earlier runs where only macOS jobs were
  queue-cancelled with zero steps after ~15 minutes.
  Queue-cancelled is not a pass; real failures are fixed
  in code, never by relaxing tests.

Friend-review additions, eighteenth review (2026-12-26,
deduplicated against the queue above; post-0.2.0 unless noted):

- Done in this change, not queued: `--wrapped` year-in-review
  poster (twelve monthly buckets, busiest month; defaults to
  the current UTC year, `--year` picks another) and the camo
  hover wording fix (bar `<title>` tooltips do not fire when
  the SVG is embedded as an image in a GitHub README).
- Already queued, not duplicated: `--anonymize` (recorded
  above as --anonymize/mask/watermark, threat model first);
  README first-screen restructure (recorded as the scope of
  the queued README layering item); built-in PNG export
  (recorded above, zero-dependency conflict).
- New queue items: real dogfood first image (paint this
  repository itself for the README lead image instead of, or
  beside, the synthetic demo — keep the synthetic label
  honest, re-decide the CI demo byte-guard, regenerate at
  release); `--hide-authors` (remove the authors panel and
  reallocate its space; distinct from masking names, design
  together with `--anonymize`, including what happens to the
  AUTHORS card); `--exclude-lockfiles` (define the lockfile
  list, how lines/hotspot denominators change, and label the
  exclusion on the poster); `--size og|banner|square` (real
  layout reflow per size, not a canvas rescale; minimum font
  sizes hold); `--theme both` (two outputs: naming, stdout
  conflict, partial-failure atomicity, Action outputs); PNG
  bridge remainder (the conversion recipe is already in the
  README — what is queued is an example workflow/Action step
  that renders and uploads a PNG artifact with runner tools,
  keeping the CLI zero-dependency); fresco/blueprint themes
  (named palettes, distinct from the queued auto/high-contrast
  work; per-palette contrast assertions); tag milestones
  (annotated vs lightweight tags, tags not reachable from
  HEAD, tagger vs commit dates, clutter cap, caveat label);
  single-author layout (reallocate the authors panel when
  there is one author, without implying a team; interacts
  with `--hide-authors`).
- Gated on a maintainer decision, recorded not stuffed in:
  GitHub Pages gallery (Pages enablement is a Settings call;
  overlaps the deferred documentation site — gallery content
  would be theme/size/wrapped examples with alt text and no
  tracking) and ecosystem cross-promotion (linking sibling
  projects waits for the promotion-timing decision).
