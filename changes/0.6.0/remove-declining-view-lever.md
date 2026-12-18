---
kind: removed
surfaces: [http-api, wire]
breaking: true
breaks:
  - RunnerDecliningView.lever
retires: deprecate-declining-view-lever
---

A runner's declining reason no longer carries `lever` in the runner registry responses or in the runner's own read. A
runner reporting a version below 0.6 is still answered with it, so a 0.5 runner keeps working until the hub's floor
reaches 0.6.

## Upgrade

Read `lever_kind`, which carries the same value.
