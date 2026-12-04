---
kind: fixed
surfaces: [board]
---

A subscription turn on OpenCode 2.4 recorded no spend estimate, so its chunk read `$0.00`: OpenCode 2.4 moved its models
catalog to a new store row, and the runner found no price for any model. The runner now reads the 2.4 row, and the 2.2
row where that is all the store holds. Turns recorded before the fix keep no estimate.
