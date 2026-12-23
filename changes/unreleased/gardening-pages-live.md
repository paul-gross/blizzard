---
kind: fixed
surfaces: [event-stream, http-api, board]
---

The Gardening pages keep current without a reload. The hub's event stream carries a new `garden-changed` frame, naming
the record, its project and the writer, whenever a cadence, scope, routine or garden proposal is created, edited,
retired, enabled, filed, passed or accepted — from the board, the CLI, the API or a `config apply` — and whenever a
routine's scopes are linked or unlinked, or an urgency retire clears a cadence's or routine's reference to it. The
board re-reads the Cadences, Scopes, Routines and Proposals tabs on it, and re-reads the cadences' errands, the Runs
tab, the findings, the scopes, and a routine's trend, sweeps and proposal counts whenever a run's chunk starts, ends or
moves on. A routine's reporting window now slides to the moment of each read, and `GET /api/routines/trend`,
`GET /api/routines/proposal-counts` and `GET /api/routines/{routine_id}/sweeps` take an optional `until`, defaulting
to the hub's now. Triaging a finding still sends no frame, so an open Findings page on another client picks it up only
on its next read.
