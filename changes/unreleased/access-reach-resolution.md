---
kind: added
surfaces: [http-api, wire]
---

`GET /api/me` adds `grants`, every grant the caller holds in the resolved tenant with its area and role; `reach`, the
verbs they hold across the tenant and those each project adds; and `sign_in`, false when the hub runs without sign-in.
Who may do what is now read from a member's grants rather than their membership's role, and every route still compares
only what is held across the tenant, so nobody gains or loses an act. `role` and `permissions` describe the tenant-wide
grant, and `role` reads `pending` for a member who holds none.
