---
kind: added
surfaces: [wire, http-api, config, store, board, cli]
---

A workflow graph, each of its nodes, a host and a runner can carry a mark, one emoji or a PNG or WebP image of at most
32 KiB, and the board shows it in place of the name where space is tight and beside the name elsewhere. A definition
states `emoji:` or `icon:` beside a name; a host and a runner set `mark.emoji` or `mark.icon_file`, which reach the hub
at the next report. Graph, host and runner reads carry `mark`, `GET /api/marks/graphs` lists the marked graphs and
nodes, and `GET /api/marks/icons/{digest}` serves an image.
