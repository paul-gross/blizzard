---
kind: added
surfaces: [http-api, wire, config, store]
---

A runner node can declare `time_limit_seconds`, and the runner setting `runner[].node_defaults.time_limit_seconds`
covers agent nodes that omit it; both are unset by default, and the hub refuses the key on a hub node or a shell node. A
worker still running that many seconds after the runner took the node on is stopped and retried as
`reaped (via time limit)`, and once retries run out the chunk escalates as `retries-exhausted`.
