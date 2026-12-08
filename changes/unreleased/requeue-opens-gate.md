---
kind: fixed
surfaces: [http-api, cli, board]
---

Requeueing a chunk escalated at a graph-declared human gate now opens a new decision there, unless the visit still holds
one, so the chunk is no longer offered to a runner to run a step whose completion the hub refuses.
