---
kind: added
surfaces: [http-api, wire, config, cli, store, board]
---

A forge record can set how much of its rate limit is held back from lower-priority callers, with
`rate_reserve_watching_pct` and `rate_reserve_sweeping_pct`, set from `blizzard hub forge`, a configuration document, the
API or the board's Setup page. Unset, they keep the earlier behaviour: 20% held from watching callers and 40% from
sweeping ones. A write holding back less from sweeping than from watching, or a share outside 0 to 100, is refused.

## Upgrade

Run `blizzard hub migrate` before starting the upgraded hub.
