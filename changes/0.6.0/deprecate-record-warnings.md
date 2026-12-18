---
kind: deprecated
surfaces: [http-api]
removes-in: "0.7"
---

The `warnings` list on the repository and work-source responses is deprecated. No write sends an old secret field any
longer, so the list is always empty; stop reading it.
