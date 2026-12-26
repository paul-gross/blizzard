---
kind: changed
surfaces: [config]
flag: agent-access
---

Every session, check and shell step the fleet launches carries `WR_FLEET=1` and none of `WH_TOKEN`, `WH_URL`,
`WH_TENANT`, `BZ_HUB_URL` and `BZ_HUB_TENANT`, whether inherited or set in `[runner.worker]`. OpenCode 2 subagents take
the environment of the turn that runs, and a takeover replaces it with your own.
