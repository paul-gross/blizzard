---
kind: fixed
surfaces: [http-api, cli, board]
---

Requeueing a chunk escalated at a human gate now opens a new decision at that gate, so the chunk waits for a person
instead of being offered to a runner whose completion the hub refuses.
