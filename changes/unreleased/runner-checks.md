---
kind: added
surfaces: [http-api, wire, store, board]
---

Define named commands on repositories, project links and workspaces with the CLI. A graph's `mode: shell` node runs
matching checks in the runner's feature environment and routes on their exit status. Each visit leaves a report with the
last 8 KiB of each output stream per check. With no matches the node passes and reports `No checks run`. Existing graphs
keep their agent behavior. Use `checks: [lint, {slug: e2e, timeout: 3600}]` to override the 30-minute default for one
shell check.

## Upgrade

Upgrade the hub first. Let chunks using existing workspaces finish before upgrading their runners, then stop each host,
back up its store, run `blizzard runner migrate --dir <host-directory>` and restart it. A workspace acquired before
directory identities were recorded cannot run named checks: the runner refuses to guess which directory it held.
