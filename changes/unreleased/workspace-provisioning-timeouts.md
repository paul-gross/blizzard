---
kind: added
surfaces: [config, wire, board]
---

A workspace record has two new settings: `git_timeout_seconds`, the timeout on each of the workspace's `git` calls
(unset keeps 300 seconds for a basic workspace and 60 for a winter one), and `winter_timeout_seconds` (default 120), the
timeout on each `winter` call. Both are also fields of the runner panel's workspace form.
