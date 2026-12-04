---
kind: added
surfaces: [http-api, cli]
---

Each setting row of `GET` and `PATCH /api/admin/settings`, and of `blizzard hub admin settings get --json`, carries the
key's declared `default`; a hub that predates it omits the field.
