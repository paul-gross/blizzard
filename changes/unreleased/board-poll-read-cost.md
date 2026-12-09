---
kind: changed
surfaces: [http-api]
---

The board's chunk list, Tracks layout and activity feed load faster on a long-running hub: a cached urgency icon
revalidates without reading the image, and the present view of the environment timeline picks each environment's
newest route in the store, in one pass over the window, and reads chunk facts for those routes alone.
