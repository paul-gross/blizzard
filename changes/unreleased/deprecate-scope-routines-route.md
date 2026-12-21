---
kind: deprecated
surfaces: [http-api]
removes-in: "0.9"
---

The hub's `GET /api/scopes/{slug}/routines` is deprecated; use `GET /api/projects/{project}/scopes/{slug}/routines`,
which names the scope's project by id or slug.
