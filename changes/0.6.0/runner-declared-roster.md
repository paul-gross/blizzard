---
kind: added
surfaces: [http-api]
---

Adds `declared_subscriptions` to each runner the runners API returns: the subscription roster the runner declared, or
`null` when it declared none. A declared empty roster reads `[]`, so it no longer looks the same as no roster.
