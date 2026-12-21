---
kind: changed
surfaces: [store]
breaking: true
breaks:
  - shell_attempt_events.start_ticks
---

The runner store's `shell_attempt_events.start_ticks` column is now 64 bits wide, so a shell check started on a host up
for more than about 249 days is recorded. A 0.6 runner never opens a store at this revision, and going back to 0.6
restores the 32-bit column with every value kept.

## Upgrade

Nothing to do on upgrade. Going back to 0.6, past the `shell_start_ticks_bigint` migration, is refused, changing
nothing, while the store holds a start time past 32 bits; [`docs/rollback.md`](../../docs/rollback.md) says how such a
host goes back.
