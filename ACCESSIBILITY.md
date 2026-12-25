# Accessibility

RepoFresco posters are SVG with `role="img"`, a `<title>`, and a
`<desc>` summarizing commits, authors, and the author-date range,
so screen readers announce the headline numbers without the chart.
Text is never the only encoding for the headline stats; the rhythm
chart's bars carry per-bucket `<title>` tooltips. Known limits: the
rhythm chart has no full data table, author/hotspot bars are
visual-first, and the single dark theme is not adjustable. Reports
and fixes are welcome via the issue tracker (label:
`accessibility`).
