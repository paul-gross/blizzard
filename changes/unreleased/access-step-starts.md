---
kind: added
surfaces: [store]
---

The hub now records when each visit to a node starts and ends: a runner's claim, a runner moving on to its next step, a
move the hub makes onto a step a runner still holds, and a hub step's first turn each start one, and moving the chunk
on, releasing its route, restarting, stopping, completing, or deleting it ends it. The upgrade records a start for every
chunk already under way. Nothing reads these records yet, so no step is refused or delayed.
