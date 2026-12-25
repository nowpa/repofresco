# Contributing to RepoFresco

RepoFresco is zero-dependency (Python 3.9+ standard library plus the
`git` binary); there is nothing to install.

## Run the tests

```bash
python3 -m unittest discover -s tests -v
python3 repofresco.py --demo -o poster.svg
```

Every behaviour change needs a test that locks it in, plus a nearby
honest case that must keep working (a poster that renders wrong is as
bad as one that crashes). Note the change under `## Unreleased` in
`CHANGELOG.md`, and keep `README.md` claims in sync with what the
code actually does — no claim without a test or a runnable example.
If the demo output changes, regenerate `examples/demo.svg` with
`python3 repofresco.py --demo -o examples/demo.svg`.

## Labels

[`.github/labels.yml`](.github/labels.yml) is the versioned source of
truth for issue labels; the maintainer syncs it to GitHub with
`gh label create`/`gh label edit` when it changes (GitHub does not
apply the file automatically).

## Maintainer releases

Bump `__version__` in `repofresco.py` (dropping the `.dev0` suffix),
move the `## Unreleased` notes in `CHANGELOG.md` under the new
version with its date, update the test count in `README.md` and
`CHANGELOG.md`, update the pinned release version in the README
single-file `curl` example and the bug-report form placeholder,
update `CITATION.cff` version/date-released to match the
changelog heading date,
regenerate `examples/demo.svg` if the demo changed,
update the README Action example pin (sixth sync item)
to the release commit SHA in a follow-up commit,
wait for exact-HEAD CI 7/7 and CodeQL before tagging,
run the full test suite, then push a matching `vX.Y.Z` tag. The release workflow re-runs the
tests, verifies that the tag, `--version`, and changelog section
agree, packages the zip and its SHA-256 checksum, attests the zip's
build provenance, and creates the GitHub release. Do not create the
release by hand first.

## Yank / rollback

Releases are immutable: a bad tag is never moved or deleted.
Ship a patch release with the fix, mark the bad release notes
as yanked with a link to the patch, and update the README
Action pin to the patch commit.

## Bug reports

Open an issue with the smallest repository (or `git log` shape) that
reproduces the problem, the command you ran, stderr, the exit code,
and your RepoFresco/Python/git versions (the bug form asks for all
of these).
Never attach a private repository's history; a synthetic repro is
enough.

AI-assisted contributions are welcome; disclose AI assistance in
the pull request description and verify every claim with a test or
runnable example, same as any other change.

By submitting a contribution you agree to license it under the MIT
License, the same license as this project (inbound = outbound).

## Release-rules applicability

Deferred/N/A for this zero-dependency, offline, single-file tool,
with reasons: JSON schema (no JSON output), telemetry opt-in and
analytics privacy (no telemetry), network backoff/API quota (no
network), dry-run/undo and feature flags (single output file,
atomic replace, overwrite warnings), config precedence/log levels
(no config file; flags only), currency (no money), browser/mobile/
print matrices (static SVG), cache invalidation (no cache),
concurrency lock (atomic replace; last writer wins), export/import
(the SVG is the export), A/B testing and research consent (no
users are experimented on), translation glossary (zh-TW summary; English is canonical),
status page/SLA/on-call/DR/multi-region/SOC2/GDPR/bug bounty and
other enterprise controls (no hosted service, no paid or
enterprise customers; revisit if that changes), fuzz/mutation/
coverage gates and backup-restore drill (post-release hardening
queue), promotion baseline (recorded in docs/release-ledger.md).
