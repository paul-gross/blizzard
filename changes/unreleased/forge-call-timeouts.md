---
kind: added
surfaces: [http-api, wire, config, store, cli, board]
---

Each forge can now set `attempt_timeout_seconds`, the bound on each connect, send, read, or pool wait of a call (default
30), and `retry_delays_seconds`, the waits before re-attempting an unavailable forge (default `[1.0, 3.0]`; `[]` for no
retry). Set or clear them through the forge API, a configuration document, `blizzard hub forge create` and `edit`, or
the board.
