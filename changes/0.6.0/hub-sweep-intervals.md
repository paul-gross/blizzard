---
kind: added
surfaces: [config, board]
---

You can now change how often the hub derives transcript events, closes work items, deletes tenant data and checks errand
schedules without restarting it. Set `interval_seconds` under `sweeps.event_derivation`, `sweeps.close_drain`,
`sweeps.tenant_teardown` or `sweeps.cadence` in hub settings. The close interval also sets the first retry delay.
