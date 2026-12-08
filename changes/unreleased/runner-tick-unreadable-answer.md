---
kind: fixed
surfaces: [cli]
---

`blizzard runner tick` against a running host no longer fails with a traceback when it cannot read the host's answer to
the pass; it exits 1 with one line naming the unreadable answer.
