---
kind: added
surfaces: [http-api, wire, store]
flag: agent-access
---

A graph marks a step whose agent acts on the hub with `acts_on_hub: true` on a runner node in agent mode. The hub
refuses to mint a graph that sets it on a hub node, a shell node or a gate, or in which a marked step could share a
session with an unmarked one, and names the two. Graph reads and the step a runner is handed carry `acts_on_hub`.
