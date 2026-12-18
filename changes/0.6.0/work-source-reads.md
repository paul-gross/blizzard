---
kind: added
surfaces: [http-api, config, cli, board]
---

A work source's `held_for_seconds` sets how long the hub reuses an item it read from the source, and `timeout_seconds`
how long one request to it may take; unset, they stay 300 and 30 seconds, and a hold of 0 holds nothing. Set them with
`blizzard hub source create` or `edit --held-for SECONDS --timeout SECONDS`, clear them with `--clear held-for`,
`--clear timeout`, or `null`, edit them on the board's work-source form, and carry them in a configuration document;
both exports write each only when set.
