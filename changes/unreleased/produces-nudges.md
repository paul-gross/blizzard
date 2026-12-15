---
kind: added
surfaces: [config, http-api, wire, store]
---

Set `nudges` on a runner agent node to choose how many times a worker that exits with a `produces:` name unsubmitted is
resumed before its exit is judged; `0` judges at once. A node without it takes `runner[].node_defaults.nudges` (default
one). Each lease keeps the count in effect when it was minted, and spends at most one nudge per exited worker.
