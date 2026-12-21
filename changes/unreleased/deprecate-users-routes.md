---
kind: deprecated
surfaces: [http-api]
removes-in: "0.9"
---

The hub's `GET /api/users` and `POST /api/users/{user_id}/role` are deprecated; use the members routes.
`GET /api/members` lists the tenant's members, giving each one's tenant role in `role` and whether they administer the
hub in `hub_admin`. `PUT /api/members/{user_id}` with the body `{"role": "guest"}`, `"contributor"` or `"admin"` sets a
member's role, and `DELETE /api/members/{user_id}` revokes the membership, which the old route did for the role
`pending`.
