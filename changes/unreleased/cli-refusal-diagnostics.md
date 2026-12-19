---
kind: fixed
surfaces: [cli]
---

`blizzard hub login` shows the hub's own words for a refused login exchange unless the hub names it the registered
PKCE mismatch; an untyped 400 or 401 no longer reads as a code mismatch. `events --all`, and runner and host
enrollment, report an unreadable hub answer with the method and path of the request that produced it.
