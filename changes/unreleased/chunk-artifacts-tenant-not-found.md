---
kind: changed
surfaces: [wire]
breaking: true
breaks:
  - GET /api/fleet/chunks/{chunk_id}/artifacts 404 application/problem+json
---

The `404` of `GET /api/fleet/chunks/{chunk_id}/artifacts` can now carry a `tenant-not-found` problem beside the one for
an unknown chunk. An unknown tenant already answered `404` with the same `detail`, as untyped JSON.

## Upgrade

A client of this route that reads every `404` as an unknown chunk must read the problem's `type` instead. Runners need
no change.
