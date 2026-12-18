---
kind: fixed
surfaces: [http-api]
---

Creating a graph whose node gives a number setting, such as `checks_timeout`, `bounce_cap` or `poll_timeout`, a value
that is not a whole number now answers 422 naming the key, not a server error.
