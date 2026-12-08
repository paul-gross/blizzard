---
kind: changed
surfaces: [cli, http-api]
---

The runner's local API refuses with a registered problem type, and `blizzard runner takeover`, `requeue`, `selftest`,
`clear-floor`, `transcript get`, `traces replay` and `tick` act on that type, showing the runner's own reason for any
refusal they do not know. Ending a takeover over the local API now answers `takeover-not-found`, apart from
`takeover-ended`, for an id never opened on a chunk another takeover holds.
