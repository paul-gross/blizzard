---
kind: changed
surfaces: [config]
---

The settings reference now explains that a runner host's `tick_seconds` must be shorter than the hub's
`runner_offline_after_seconds` so the runner checks in before the hub calls it offline. Neither daemon checks the pair.
