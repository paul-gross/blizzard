---
kind: fixed
surfaces: [http-api, cli, board]
---

A subscription window the provider reports with a utilization but no reset has not started, and no longer holds a runner
back as if it were unreported. Pace and utilization admit it, reading `<window>: not started`; a window the sample does
not report at all still holds. `GET /api/host/subscriptions` carries such windows in `not_started_windows`,
`blizzard runner external-usage probe` prints `<window>: not started`, and the board's Host tab shows the window as not
started.
