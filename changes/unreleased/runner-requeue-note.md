---
kind: added
surfaces: [cli, http-api, wire, store]
---

`blizzard runner requeue <chunk> --note <text>` leaves a note for every later session on the chunk, shown by
`blizzard runner chunk notes` as a `requeue` note recorded under the runner's name. The chunk's detail carries these
notes under `runner_requeues`.

## Upgrade

Run `blizzard hub migrate` before starting the upgraded hub, and upgrade the hub before its runners: a hub that predates
this release drops a runner's requeue note, while the requeue itself goes ahead.
