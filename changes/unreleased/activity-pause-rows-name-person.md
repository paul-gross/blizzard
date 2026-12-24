---
kind: changed
surfaces: [board, http-api, event-stream]
---

A chunk's paused and resumed rows in the board's activity feed name who paused or resumed it, both as the live update
arrives and after a reload; `GET /api/activity` and the live `chunk-changed` update carry that person's username in
`by`.
