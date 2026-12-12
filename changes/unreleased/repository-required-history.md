---
kind: added
surfaces: [cli, config, http-api, wire, store]
---

Repositories can require `linear` or `single-commit` history with `--history` or the `history` configuration field.
Delivery checks the captured requirement for unmerged pull requests under `merge-on-checks`. `linear` uses rebase merge
only and `single-commit` uses squash only; a disabled required method escalates `forge-config` with the configured
methods and no fallback. The base is rechecked before merging; if it moved, delivery waits for a fresh comparison.
Already merged pull requests can still be recovered.

## Upgrade

Back up and migrate both the hub store with `blizzard hub migrate --dir <hub-dir>` and each runner host store with
`blizzard runner migrate --dir <host-dir>` using the new release. Deploy the runners and run `blizzard hub graph sync`
before opting in; chunks pinned to older graph mints retain their old prompts, which cannot repair the new causes, so
use the ordinary graph lifecycle to move or finish them. Use the current CLI or `GET /api/config/export/full` for an
export that preserves `history`; the legacy `GET /api/config/export` omits it.
