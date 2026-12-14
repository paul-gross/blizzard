---
kind: added
surfaces: [config, http-api, store]
---

How many times landing reruns a failed check inherited from the base branch is now set by the hub setting
`node_defaults.ci_reruns` (default 1), and a hub node in a graph can set its own `ci_reruns`, which wins. The count is
per check, per head commit; `0` turns reruns off. The graph view returns a node's `ci_reruns`, `null` where the graph
authored none. The upgrade adds one column to the hub store; a graph minted before it reruns with the hub setting, and a
delivery that already reran a check once does not rerun it again at the default.
