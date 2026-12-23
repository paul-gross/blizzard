---
kind: fixed
surfaces: [event-stream, board]
---

The Gardening pages keep current without a reload. The hub's event stream carries a new `garden-changed` frame, naming
the record, its project and the writer, whenever a cadence, scope, routine or garden proposal is created, edited,
retired, enabled, filed, passed or accepted — from the board, the CLI, the API or a `config apply` — and whenever a
routine's scopes are linked or unlinked, or an urgency retire clears a cadence's or routine's reference to it. The
board re-reads the Cadences, Scopes, Routines and Proposals tabs on it, and re-reads the cadences' errands, the Runs
tab, the findings, the scopes and the proposal counts whenever a run's chunk starts, ends or moves on.
