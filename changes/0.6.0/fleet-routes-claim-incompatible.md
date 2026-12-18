---
kind: changed
surfaces: [wire]
breaking: true
breaks:
  - GET /api/fleet/chunks/{chunk_id}/envelope 409 application/problem+json
  - POST /api/fleet/chunks/{chunk_id}/route-token 409 application/problem+json
---

`GET /api/fleet/chunks/{chunk_id}/envelope` and `POST /api/fleet/chunks/{chunk_id}/route-token` can now answer `409`
with a `claim-incompatible` problem, when a graph's shell node needs a capability the runner lacks. The `409` problems
they already answered are unchanged. A 0.5 runner that meets the new one keeps its binding and retries.

## Upgrade

Upgrade every runner before minting a graph with a `mode: shell` node. A client of either route must read the problem's
`type` before treating a `409` as final.
