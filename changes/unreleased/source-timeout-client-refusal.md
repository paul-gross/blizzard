---
kind: changed
surfaces: [cli]
---

`blizzard hub source create` and `edit` now refuse a `--timeout` of 0, a negative number, `nan` or `inf` before
reaching the hub.
