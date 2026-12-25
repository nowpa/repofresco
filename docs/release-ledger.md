# Release ledger

Maintainer bookkeeping, kept in the repo so the numbers behind
promotion and release decisions are auditable.

## Promotion baseline

Recorded 2026-12-25, before the next release:

| Metric | RepoFresco | Neighbours (stars, same day) |
|---|---|---|
| Stars / forks / watchers | 0 / 0 / 0 | github-readme-stats 79,843 · metrics 17,566 · Gource 13,255 · git-stats 6,595 · gitinspector 2,525 · GitHub Stats Extended 1,901 |

North-star metric: posters embedded in other repositories'
READMEs. Re-record at each release; do not promote on
unrecorded numbers.

## Version decision

Next release is **0.2.0**, not 0.1.2: it adds user-facing
features (`--year`, `--theme`), changes poster layout (caveat
footer), and changes counting on some posters (rename
generations, custom refs, fail-closed scope). Pre-1.0 semver:
minor bump for features/behaviour changes, patch for fixes
only. `__version__` on `main` reads `0.2.0.dev0` until the
release day, when the bump touches five places together:
`repofresco.py`, `CHANGELOG.md` heading/date, README test
count + single-file curl pin, the bug-report form placeholder,
and `CITATION.cff` version/date-released. Release date is the
coordinator's call (one project per day across the queue);
no tag is pushed before that date is assigned.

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
OpenSSF Scorecard: the workflow was tried and removed — this
repository's Actions policy allows only GitHub-owned actions
(`allowed_actions: selected`, `github_owned_allowed: true`),
so `ossf/scorecard-action` fails at startup. Enabling it is a
maintainer decision to allowlist `ossf/scorecard-action@*` in
Settings → Actions; until then CodeQL + dependency review are
the automated supply-chain checks. Deferred with reasons:
PyPI/Homebrew/Docker packaging and a
published GitHub Action (account/commercial decisions for the
maintainer; `action.yml` in the tree is usable via a git ref
in the meantime), Discussions/Sponsor (enable when there are
users), fuzz/mutation/coverage gates (post-release hardening).

Branch protection note: 7 required checks, strict, linear
history, force-push/deletion blocked, conversation resolution
required; `enforce_admins` is off and PR review is not
required because this is a single-maintainer repository where
the maintainer is the only writer — the discipline substitute
is waiting for exact-HEAD CI green before tagging, recorded
here so the setting is a decision, not an oversight.

## 24-item queue mapping (RepoFresco share)

Done in tree: CITATION, .well-known/security.txt,
ACCESSIBILITY, social-preview PNG (upload pending manual
Settings step), demo GIF (25 frames), zh-TW README, promotion
baseline above, examples in CI, composite action.yml.
Deferred with reasons above: PyPI/uvx, Homebrew/Docker, MCP,
VS Code extension, Discussions, documentation site,
Sponsor/FUNDING, web scanner/paid/enterprise SLA — account or
commercial decisions for the maintainer. Other projects'
queue items (CapOrClean SARIF etc.) live in their ledgers.

CodeQL evidence: default setup (no workflow file in tree);
exact-HEAD runs are visible via `gh run list` (e.g. run
51835347985 success on fc7ccfe, alerts 0). The README Action
example pin is the sixth release-sync item: update it to the
release tag's commit SHA in a follow-up commit; the release
workflow guards that it is a full SHA.

## Friend-review queue (deduplicated, post-0.2.0 unless noted)

Near: per-stage budget/--fast, truncation caveats (partly
done), co-author counting, bot exclusion, tz/date-mode,
hotspot churn, action outputs/python-executable (done),
XML fuzzing, theme auto/high-contrast, JSON/Markdown output,
log-scale rhythm, version single-source-of-truth (with the
Action-pin sixth sync item), README layering, path/compare
views, bus factor. Long-term / maintainer decision: SLSA L3,
Scorecard allowlist (nowpa Settings decision), Marketplace
listing, PNG export (zero-dependency conflict) — recorded,
not stuffed into 0.2.0.

Post-0.2.0 queue additions: --since/--until, --anonymize/mask/watermark (threat model first), north-star measurement.

Performance note: local full suite 514.9s under
20-line contention (CI ubuntu 10-20s, windows 53-79s);
re-measure quiet before freeze. dependency-review is
configured (PR-only) but has never run (0 PRs).
