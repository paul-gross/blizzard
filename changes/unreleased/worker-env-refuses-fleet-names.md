---
kind: changed
surfaces: [config]
---

`[runner.worker]` `env` and `env_file` now refuse `WR_FLEET` and `WH_TOKEN`, as they refuse every name the runner writes
into a session itself.

## Upgrade

Remove `WR_FLEET` and `WH_TOKEN` from `[runner.worker]` `env`, in the runner's stored settings too, and from the file
`env_file` names, before you upgrade. A runner still stating either in `env` starts halted, naming the setting; one
whose `env_file` states it fails every worker launch, naming the file and line.
