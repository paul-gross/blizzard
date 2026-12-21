---
kind: deprecated
surfaces: [http-api]
removes-in: "0.9"
---

The hub's `POST /api/graphs/{graph_id}/follow-latest` is deprecated; send the same `follow_latest` body to
`PATCH /api/graphs/{graph_id}`, which answers `200` rather than `202`.
