---
kind: fixed
surfaces: [http-api, wire]
---

The shared authentication refusals on three fleet routes now answer as typed problems (`application/problem+json` with a
`type`) and are declared in the OpenAPI document. The routes are the two fenced releases (`release-throttled` and
`release-incomplete-binding` under `POST /api/fleet/chunks/{chunk_id}/`) and the chunk artifacts read
(`GET /api/fleet/chunks/{chunk_id}/artifacts`), and the refusals are `401` for a missing, unresolved or revoked token,
`400` for a tenant mismatch, `404` for an unknown tenant, `403` for a retired runner, and `503` when the hub store is
unavailable. Each keeps its status code and its string `detail`; before, they answered `application/json` with only
`detail`.
