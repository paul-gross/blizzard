---
kind: added
surfaces: [http-api, wire]
---

Five verbs divide today's broad ones: `garden:triage`, `routine:edit`, `cadence:edit`, `link:edit`, and `project:edit`.
`admin` holds all five and `contributor` holds `garden:triage`, so `GET /api/me` lists them; no route asks for one yet,
so nobody gains or loses an act. `GET /api/verbs` answers every tenant verb, what it allows, and whether it can be held
in a project or only across the tenant.
