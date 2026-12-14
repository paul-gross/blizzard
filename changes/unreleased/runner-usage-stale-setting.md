---
kind: added
surfaces: [config]
---

How old a subscription usage reading may grow before the hub calls it stale is now the live
`runner_usage_stale_after_seconds` setting, defaulting to 900 seconds. Changes apply to the next request without
restarting the hub.
