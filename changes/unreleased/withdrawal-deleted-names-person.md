---
kind: fixed
surfaces: [board, event-stream]
---

When a withdrawn work item takes a chunk with it, the board's activity feed and the live `deleted` update now name the
person who withdrew it by username rather than by an opaque user id. After rolling the hub back past this release, an
act by a person whose username matches a host name or a word the hub records for its own acts shows that person's user
id instead of their name.
