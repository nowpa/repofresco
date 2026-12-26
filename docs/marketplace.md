# GitHub Marketplace listing — prepared, not listed

Status (2026-12-26): **prepared, not listed.** Listing is a
maintainer decision tied to a release: GitHub publishes an
Action to the Marketplace from a release draft (the
"Publish this Action to the GitHub Marketplace" checkbox,
after accepting the Marketplace developer agreement), so
there is nothing to submit from the tree alone and no
listing is claimed until that release exists. Until then
the composite action is usable by git ref, as the README
shows. Marketplace listing itself is free; no paid plan is
involved.

## Listing copy (ready to paste)

- **Name:** RepoFresco poster
  (from `action.yml`; Marketplace names must be unique —
  re-check at listing time, and rename in `action.yml`
  first if taken, since the name is read from there.)
- **Description:** Render a git history poster (SVG) for
  the checked-out repository
  (64 of the 125-character Marketplace limit; guarded by
  `test_action_yml_marketplace_ready` in the test suite.)
- **Branding:** icon `image`, color `orange`
  (both from the Marketplace's allowed sets; also guarded
  by the same test.)
- **Primary category (suggested):** Utilities.
  **Secondary (suggested):** Continuous integration.
  Categories are picked in the release-draft UI, not in
  the tree; these are suggestions, not a submission.
- **Inputs/outputs:** as declared in `action.yml`
  (`repo`, `output`, `title`, `year`, `theme`, `wrapped`,
  `python-executable`; output `poster`). Every input is
  passed through `env:`, never interpolated into the shell
  script, so listing review sees no script-injection
  pattern.

## Maintainer checklist for listing day

1. Tag the release whose tree contains the final
   `action.yml`; wait for exact-HEAD CI green first.
2. In the release draft, tick "Publish this Action to the
   GitHub Marketplace", accept the developer agreement if
   prompted, pick the categories above, and confirm the
   name/description/branding preview matches this file.
3. After publishing, verify the listing page renders the
   README usage example, then update the README wording
   ("until a Marketplace listing is decided") and this
   file's status line in the next patch — do not claim the
   listing before it is live.
4. Keep the git-ref usage example in the README either
   way; it is the SHA-pinning path for supply-chain-
   conscious users.
