---
kind: changed
surfaces: [store]
flag: agent-access
---

A step never resumes a session opened by a step with other access to the hub: when a chunk moves to another graph and
one of the two steps sets `acts_on_hub`, the next step starts a new session. Each lease records the value it opened
with.
