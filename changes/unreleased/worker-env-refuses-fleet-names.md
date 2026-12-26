---
kind: changed
surfaces: [config]
---

`[runner.worker]` `env` and `env_file` now refuse `WR_FLEET` and `WH_TOKEN`, as they refuse every name the runner writes
into a session itself. Remove either name from them before you upgrade.
