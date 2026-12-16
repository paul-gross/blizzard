---
kind: fixed
surfaces: [store]
---

On PostgreSQL, a worker's question is no longer recorded against an attempt that has just ended, and a forced takeover
no longer goes ahead over a result the worker has just submitted.
