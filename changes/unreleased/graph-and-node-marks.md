---
kind: added
surfaces: [http-api, store, cli]
---

A workflow graph and each of its nodes can carry a mark: `emoji:` or `icon:`, a PNG or WebP file of at most 32 KiB,
beside its name in the definition. Graph reads carry `mark`, `GET /api/marks/graphs` lists the marked graphs and nodes,
and `GET /api/marks/icons/{digest}` serves an image.
