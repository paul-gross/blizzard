---
kind: added
surfaces: [http-api, cli, board]
---

A chunk can be placed in the ready queue or the backlog relative to other chunks: at the front, right after or right
before another chunk, anywhere between two chunks that need not be neighbours, or in the gap between two neighbours, the
head or the tail standing for an open edge. `POST /api/queue/placement` and `POST /api/backlog/placement` take one form
each, and a gap whose edges are no longer neighbours is refused with nothing moved, so a placement made from a stale
view never lands somewhere unintended. `blizzard hub queue move` and `blizzard hub backlog move` name each form as an
option, and the board's drag places the chunk between its visible neighbours.
