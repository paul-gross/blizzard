---
kind: added
surfaces: [http-api, wire, config, store, cli, board]
---

A forge now carries how its calls are timed: `attempt_timeout_seconds`, how long one call attempt may take (default 30),
and `retry_delays_seconds`, the waits before re-attempting an unavailable forge (default `[1.0, 3.0]`; `[]` for no
retry). Both are `null` when unset. `POST` and `PATCH /api/forges` take them, a forge read and a configuration
document's forge entry carry them, and a `null` returns either to its default. `blizzard hub forge create` and `edit`
take `--attempt-timeout` and `--retry-delays` (`1,3`, or `none`), `edit` takes `--clear attempt-timeout` and
`--clear retry-delays`, and `get` prints both. An edit reaches the forge's adapters on their next use.
