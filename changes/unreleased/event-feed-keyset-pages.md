---
kind: added
surfaces: [http-api, wire, cli, store]
---

Every row of the event log is now readable, however large a burst is. `GET /api/events` takes `cursor`, `until`
(exclusive) and `kind` (an exact match; `needs-human` reads only the open escalations), accepts a `limit` up to 1000,
and answers `next_cursor`, `null` exactly on the last page. A call with no `cursor` still returns the newest page, 200
rows by default. `blizzard hub events` gains `--until`, `--kind`, `--cursor` for one page and `--all` for every page,
and its `--limit` now reaches 1000. The `event_log` table gains the indexes that serve these reads.

## Upgrade

Run `blizzard hub migrate` before starting the upgraded hub.
