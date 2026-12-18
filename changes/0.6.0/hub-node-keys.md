---
kind: added
surfaces: [config, http-api, store]
---

A hub node in a graph can now set `stuck_after`, `park_poll_floor_seconds` and `action_timeout_seconds`, each winning
over the hub setting it names (`action_timeout_seconds` over `action_pass_seconds`). The graph view returns them, and a
node's `bounce_cap`, `poll_interval_seconds` and `poll_timeout_seconds`, each `null` where the graph authored none. The
upgrade adds three columns to the hub store; graphs minted before it behave as they did.
