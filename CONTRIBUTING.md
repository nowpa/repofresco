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

## Maintainer releases

Bump `__version__` in `repofresco.py`, move the `## Unreleased` notes
in `CHANGELOG.md` under the new version, run the full test suite,
then push a matching `vX.Y.Z` tag. The release workflow re-runs the
tests, verifies that the tag, `--version`, and changelog section
agree, packages the zip and its SHA-256 checksum, attests the zip's
build provenance, and creates the GitHub release. Do not create the
release by hand first.

## Bug reports

Open an issue with the smallest repository (or `git log` shape) that
reproduces the problem, the command you ran, and what you expected.
Never attach a private repository's history; a synthetic repro is
enough.

By submitting a contribution you agree to license it under the MIT
License, the same license as this project (inbound = outbound).
