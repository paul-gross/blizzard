---
kind: changed
---

The packaged development workflows now hold a chunk's tests to the project's testing conventions: build writes tests
that pin what the change adds or changes and runs the targeted tests and deterministic verification steps, plan review
treats new behavior that no test pins or will pin as must-fix, and review judges a fourth axis, test quality.

## Upgrade

Re-mint the packaged graphs with `blizzard hub graph sync`. A chunk already pinned keeps its version.
