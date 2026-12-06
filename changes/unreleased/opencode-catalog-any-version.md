---
kind: fixed
surfaces: [board]
---

A subscription turn on OpenCode 2.4.5 recorded no spend estimate, so its chunk read `$0.00`: OpenCode 2.4.5 moved its
models catalog to a new store row again, and the runner found no price for any model. The runner now reads the newest
catalog row the store holds, whatever its version number. Turns recorded before the fix keep no estimate.
