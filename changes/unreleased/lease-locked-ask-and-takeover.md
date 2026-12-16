---
kind: fixed
surfaces: [store]
---

On PostgreSQL, a worker's ask or an operator's takeover racing a lease's closure or a buffered completion now waits for
that write, and decides on what it left.
