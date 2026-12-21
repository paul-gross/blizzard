---
kind: removed
surfaces: [wire]
breaking: true
upgrade-guide: runners-below-06-are-refused
---

The hub↔runner floor rises from 0.5 to 0.6: a 0.7 hub refuses a runner below 0.6 at registration with
`409 RunnerVersionRefusal`. The hub no longer serves a 0.5 runner the claim refusal shapes it released, nor each
binding's `agents` and each declining reason's `lever` on its registration response and its own runner read; every
runner gets the published forms.

## Upgrade

Move every runner still on 0.5 to 0.6, the hub's current line, before moving the hub to 0.7 (a hub still on 0.5 moves to
0.6 first, then its runners); then upgrade the runners to 0.7 after the hub as usual. A runner left on 0.5 halts,
refused at registration, until its host is upgraded and the runner restarted.
