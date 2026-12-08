---
kind: changed
surfaces: [cli, http-api]
---

The runner's local API refuses with a registered problem type, and `blizzard runner takeover`, `requeue`, `selftest`,
`clear-floor`, `transcript get`, `traces replay` and `tick` act on that type, showing the runner's own reason for any
refusal they do not know. `blizzard runner takeover --end` now refuses a takeover never opened on the chunk instead of
calling it ended elsewhere.
