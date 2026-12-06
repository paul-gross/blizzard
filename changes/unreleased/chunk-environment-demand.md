---
kind: added
surfaces: [http-api, wire, cli]
---

An unclaimed chunk can carry a positive environment demand, set with `blizzard hub chunk set
--environments-wanted` or
the chunk PATCH API. Chunk and queue reads report the demand separately from the number of environments currently held
by a route.
