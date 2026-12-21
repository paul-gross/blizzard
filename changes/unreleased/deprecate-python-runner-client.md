---
kind: deprecated
surfaces: [cli]
removes-in: "0.9"
---

The `blizzard runner` commands that talk to a running runner are deprecated; run the same command as `winter runner`.
Each still works and names its replacement on stderr. The local commands, `init`, `migrate`, `host`, `ingest`,
`store reset`, `harness status`, `external-usage probe`, `prompt list`, `prompt get`, `prompt diff`, `prompt status`,
`transcript backfill`, `transcript reship` and the `opencode` commands, are on `winter-fleet runner`.

`winter runner` needs a running host. `add`, `retire`, `tick`, `token set`, `prompt install`, `prompt clear`,
`workspace …` and `subscription …` also work on a stopped one: use `winter-fleet runner` for that, as when a runner's
token is set before the host's first start.
