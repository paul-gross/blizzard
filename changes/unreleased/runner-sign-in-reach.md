---
kind: changed
surfaces: [http-api, wire]
---

Signing in to a runner or host through the hub now needs `fleet:view` across the runner's or host's tenant. A member who
holds roles only in some projects is refused as if the runner or host were unknown, as a non-member is. The sign-in
token adds `verbs`, the verbs the person holds across the tenant, sorted, and its `role` always names a built-in role:
`guest` for a role the tenant defined, so a runner that reads only `role` still signs the person in. A new
`POST /api/fleet/sign-ins/confirm` lets a runner or host ask, with its own credential, whether a person may still be
signed in there: `200` with their username, role and verbs, or `403` `sign-in-ended`. No runner asks yet.
