---
kind: deprecated
surfaces: [http-api, wire]
removes-in: "0.9"
---

The `pm-items` routes are deprecated; read the same answer from the path ending in `work-items`. On the hub,
`GET /api/chunks/{chunk_id}/pm-items` becomes `GET /api/chunks/{chunk_id}/work-items`, and
`GET /api/fleet/chunks/{chunk_id}/pm-items` becomes `GET /api/fleet/chunks/{chunk_id}/work-items`. On the runner,
`GET /runners/{runner_id}/api/chunks/{chunk_id}/pm-items` becomes
`GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items`.
