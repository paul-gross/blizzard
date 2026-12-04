---
kind: added
surfaces: [http-api, wire]
---

The hub exposes `GET /api/fleet/chunks/{chunk_id}/artifacts` for the latest node artifacts, including those of ended
chunks. Runners use this narrower read for worker artifact list and get requests instead of loading the whole envelope.
