---
kind: added
surfaces: [config]
---

Adds the hub settings `node_defaults.bounce_cap` (default 5), `node_defaults.poll_interval_seconds` (30),
`node_defaults.poll_timeout_seconds` (10800), `node_defaults.stuck_after` (3) and
`node_defaults.park_poll_floor_seconds` (120): what a hub node falls back to where its graph authored no value of its
own. A node's own `bounce_cap`, `poll_interval` or `poll_timeout` still wins. They are live settings, so an edit through
the admin settings reaches chunks on graphs minted before it on their next turn, with no restart.
