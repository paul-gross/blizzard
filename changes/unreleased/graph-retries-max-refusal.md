---
kind: fixed
surfaces: [http-api]
---

Minting a graph whose `retries.max` is not a number, such as `abc` or a list, now answers `422` naming the node and the
key instead of a `500`.
