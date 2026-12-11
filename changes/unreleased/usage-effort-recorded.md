---
kind: added
surfaces: [wire, store, egress]
---

Every usage fact now records the effort its invocation was launched at, in the harness's own name after
`[effort.aliases]`, and the egress `invocations` dataset carries it as a nullable `effort` column after
`harness_version`. A worker and its judge each record the effort their own launch sent. `null` means unknown: no effort
was sent, as with an OpenCode 2 lease whose model does not resolve, or the fact predates this release.
`blizzard hub analytics summary --effort` now narrows every operational dataset, and the matching `effort` query
parameter every operational analytics route, by the effort a usage fact recorded.

## Upgrade

Run `blizzard hub migrate` and `blizzard runner migrate --dir <host-directory>` before starting the upgraded hub and
hosts. Neither revision backfills: facts recorded before the upgrade read `null`, so effort comparisons start from the
day both are upgraded.
