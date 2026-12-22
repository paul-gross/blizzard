---
kind: added
surfaces: [config, cli]
---

A runner can prepare environments with the Rust Winter CLI: set a workspace's `provider` to `"winter-workspace"`, once
the steps its setting documents are done. The matching worker prompt ships as the `winter-workspace` sample. `winter`
still drives the Python CLI and stays the default.
