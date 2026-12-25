# Accessibility

RepoFresco posters are SVG with `role="img"`,
`aria-labelledby` pointing at a `<title>` and a `<desc>`
summarizing commits, authors, the author-date range, and any
caveats (shallow clone, other refs not included, uncommitted
changes, …), so screen readers announce the headline numbers
and the caveats without the chart. Caveats are also visible
as footer text at 13pt, never squeezed into the subtitle.
Text is never the only encoding for the headline stats; the
rhythm chart's bars carry per-bucket `<title>` tooltips.
`--theme light` offers a light palette for readers who need
it. Known limits: the rhythm chart has no full data table,
author/hotspot bars are visual-first, and there is no
high-contrast theme beyond dark/light. Reports and fixes are
welcome via the issue tracker (label: `accessibility`).
