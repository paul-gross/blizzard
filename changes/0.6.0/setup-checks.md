---
kind: added
surfaces: [http-api, wire, store]
---

The hub API can now list and edit named checks on repositories, project repository links and project workspaces. Each
`/checks` collection returns its local revision for `If-Match` edits and the effective commands after inheritance.
