---
kind: added
surfaces: [http-api]
---

An urgency's view from `GET /api/urgencies` and `GET /api/urgencies/{key}` now carries `retire_refusal`: why a retire by
the reading caller, naming no `move_to`, would be refused — `is_default`, `in_use` or `move_refused` — or `null` when
nothing refuses it.
