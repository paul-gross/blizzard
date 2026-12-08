---
kind: changed
surfaces: [board]
---

The step drawer reads a transcript only for a step known to have run on a runner. A step whose executor is unknown or
not one this board lists says it has no transcript to read, rather than requesting one.
