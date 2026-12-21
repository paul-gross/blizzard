---
kind: deprecated
surfaces: [cli]
removes-in: "0.9"
---

The `blizzard hub` commands that talk to a running hub are deprecated; run the same command as `winter hub`. Each still
works and names its replacement on stderr. The local commands, `init`, `migrate`, `host`, `config check-forges`,
`config import-legacy` and `secret rotate-key`, are on `winter-fleet hub`.
