---
kind: fixed
surfaces: [http-api, wire]
---

The OpenAPI document now declares the shared authentication refusals on three fleet routes, the two fenced releases
(`release-throttled` and `release-incomplete-binding` under `POST /api/fleet/chunks/{chunk_id}/`) and the chunk
artifacts read (`GET /api/fleet/chunks/{chunk_id}/artifacts`): `401` for a missing, unresolved or revoked token, `400`
for a tenant mismatch, `404` for an unknown tenant, and `403` for a retired runner. The responses themselves are
unchanged.
