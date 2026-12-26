---
kind: changed
surfaces: [http-api, wire]
---

A member whose role covers only some projects now gets live updates from `GET /api/events/stream` for those projects
alone, under random event ids and naming no runner; a member who sees the whole tenant gets the same updates as before.
Changing or revoking a member's role ends that person's open streams in the tenant, so their client reconnects with what
they may now see. Completing a chunk, or reopening it, also sends an update for each chunk that depends on it.
