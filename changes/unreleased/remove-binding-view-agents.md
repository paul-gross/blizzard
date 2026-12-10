---
kind: removed
surfaces: [http-api, wire]
breaking: true
breaks:
  - RunnerBindingView.agents
retires: deprecate-binding-view-agents
---

A runner binding no longer carries `agents` in the runner registry responses or the runner registration response. A
runner reporting a version below 0.6 is still answered with it, so a 0.5 runner keeps working until the hub's floor
reaches 0.6.

## Upgrade

Read the runner's own `agents`, which sits beside its bindings and is unchanged.
