---
kind: added
surfaces: [http-api, wire, config, store]
---

A runner node can declare `time_limit_seconds`, a positive whole number of seconds that bounds one attempt on the wall
clock. The hub refuses the key on a hub node, on a shell runner node, and at zero or below. Graph reads and the node
envelope a runner receives carry the value, `null` when the node does not declare it.

Set `runner[].node_defaults.time_limit_seconds` for agent nodes that omit the key; it is unset by default, so an attempt
has no limit. Each lease keeps the limit in effect when it was minted. An attempt past its limit is stopped and fails as
`reaped (via time limit)`, spending a retry; the last retry escalates `retries-exhausted` naming the limit.
