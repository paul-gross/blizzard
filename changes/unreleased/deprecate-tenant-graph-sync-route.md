---
kind: deprecated
surfaces: [http-api]
removes-in: "0.9"
---

The hub's `POST /api/graphs/sync` is deprecated; use `POST /api/admin/graphs/sync`. The replacement reconciles the
packaged graphs into every open tenant rather than only the request's, answers per tenant, and takes a hub administrator
where the old route took anyone who may edit the tenant's graphs.
