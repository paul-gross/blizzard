---
kind: deprecated
surfaces: [cli]
removes-in: "0.6"
---

The numeric `POSITION` argument of `blizzard hub queue move` and `blizzard hub backlog move` is deprecated. It still
moves the chunk to that index and now warns that it is deprecated. Name the place with an option instead: `--front`,
`--after CHUNK`, `--before CHUNK`, `--between AFTER BEFORE`, or `--gap LEFT RIGHT`, with `-` for the front or the end.
`POSITION 0` becomes `--front`, and any other index becomes `--after` the chunk shown just ahead of it.
