---
kind: changed
surfaces: [board, http-api]
---

The hub reuses each work item it reads from GitHub for 5 minutes, so repeat reads from `GET /api/work-items` mostly make
no call to the forge, and an edit made on the forge can take up to 5 minutes to show in the hub's reads. The board holds
the titles it has read for 45 to 75 minutes, so an edit can take longer to show there. The hub's own label and close
writes show at once, a failed read is tried again on the next request, and each entry's `fetched_at` now says when the
item was read from its source. The hub's own work items are never held.
