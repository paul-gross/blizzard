---
kind: fixed
surfaces: [cli, store]
---

On SQLite, a `blizzard runner migrate --down` that failed while removing the runner store's shell-step, check-timeout,
time-limit or nudge-budget changes can now be re-run past them.
