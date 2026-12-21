---
kind: added
surfaces: [cli]
---

`winter-fleet hub config check` checks every key the hub's configuration file holds as the hub validates it on load,
without opening its store, binding a port or writing anything, and exits 1 naming the first key it refuses. A key the
store owns once seeded is checked as the file holds it, though a running hub takes the store's value instead. The
OpenCode 2 harness now runs its driver only from the `winter-fleet` installed beside the runner's interpreter; a missing
one fails the turn naming the path it expected.
