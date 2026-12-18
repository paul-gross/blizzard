---
kind: added
surfaces: [config, store]
---

Set `runner[].node_defaults.retries_max` (2 retries) and `runner[].node_defaults.checks_timeout_seconds` (600 seconds
per agent check) for nodes that omit those limits. Each lease keeps the values in effect when it was minted.
