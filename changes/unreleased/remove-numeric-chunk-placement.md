---
kind: removed
surfaces: [cli]
breaking: true
breaks:
  - blizzard hub queue move CHUNK_ID POSITION
  - blizzard hub backlog move CHUNK_ID POSITION
  - "hub queue move <argument 2>"
  - "hub backlog move <argument 2>"
retires: relative-chunk-placement-position-deprecated
upgrade-guide: numeric-placement-removed-from-queue-and-backlog-moves
---

`blizzard hub queue move` and `blizzard hub backlog move` no longer accept the numeric `POSITION` argument. A numeric
argument is refused with exit code 2 and the replacement. `--front`, `--after`, `--before`, `--between` and `--gap` are
unchanged, and so are the `POST /api/queue/position` and `POST /api/backlog/position` routes.

## Upgrade

Replace `POSITION 0` with `--front`. Replace any other index `N` with `--after` the chunk at index `N - 1` of the list
with the moving chunk left out.
