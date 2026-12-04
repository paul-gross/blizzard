---
kind: added
surfaces: [wire, http-api, store]
---

Each subscription usage view now carries a `fingerprint` of the provider account behind it, and the new
`GET /api/subscriptions` lists the tenant's subscriptions with those sharing a fingerprint across hosts grouped as one
plan. Throttling stays per host.
