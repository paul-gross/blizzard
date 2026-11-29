---
kind: changed
surfaces: [board]
---

The hub holds each work item it reads from GitHub for 5 minutes, so the board and `GET /api/work-items` ask the forge at
most once per item in that time. An edit made on the forge can now take up to 5 minutes to show. The hub's own label and
close writes show at once, each entry's `fetched_at` says when the item was read from GitHub, a failed read is tried
again on the next request, and the hub's own work items are never held.
