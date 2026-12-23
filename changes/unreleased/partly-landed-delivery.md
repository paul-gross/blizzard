---
kind: fixed
surfaces: [http-api, wire, cli, board]
---

A chunk that has landed on some of its repositories but not all reads **partly landed**, with a count such as
`landed 2 of 3`, rather than landed. Every chunk view carries the hub-derived `landed_count` and `landing_total`; the
board's Delivery list and cards keep such a chunk with the deliveries in progress until it ends and link its open PR
beside its landed commits, the board card, list row and chunk detail show the count, and `winter hub chunk list` and
`chunk get` print it; once done or stopped, it sorts with the landed chunks and the list marks it ended. A repository
already landed no longer reads `awaiting-merge` in a chunk's flow places. `landed` keeps meaning any repository landed.
