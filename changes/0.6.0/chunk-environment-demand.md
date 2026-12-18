---
kind: added
surfaces: [http-api, wire, cli]
upgrade-guide: environment-demand-and-check-directories
---

An unclaimed chunk can carry a positive environment demand, set with `blizzard hub chunk set
--environments-wanted` or
the chunk PATCH API. Chunk and queue reads report the demand separately from the number of environments currently held
by a route.

Workspace providers report a per-claim limit: basic supports one and winter supports its pool size. Node checks use the
provider's spawn root when available. Multi-environment providers without a spawn root are refused at host load.

## Upgrade

Migrate the hub before upgrading runners, and migrate each runner host store before starting it. Review
multi-environment provider spawn roots and relative check directories before upgrading.
