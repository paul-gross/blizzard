---
kind: added
surfaces: [cli]
---

Where `WR_FLEET` is set, `winter hub` never reads the machine's saved sign-in. It sends the token in `WH_TOKEN`, only to
`WH_URL` and in `WH_TENANT`, or no credential when there is none; a hub that wants one is reported as
`this step has no
access to the hub`, and `login` and `logout` refuse. `winter-fleet runner init` and `blizzard hub` use
no saved sign-in there either, and `blizzard hub login` and `logout` refuse too.
