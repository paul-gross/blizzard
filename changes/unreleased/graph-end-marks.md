---
kind: added
surfaces: [wire, http-api, config, store, board, cli]
---

Graph authors can set an emoji or icon under `ends.done` and `ends.stopped`. The board shows the `done` mark in the
diagram and each end's mark on the chunk's step and in its history. Graph reads and `GET /api/marks/graphs` include the
marks in `ends`.
