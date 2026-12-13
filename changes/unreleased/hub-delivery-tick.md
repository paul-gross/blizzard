---
kind: added
surfaces: [config]
---

The hub delivery driver’s idle interval is now the live `delivery_tick_seconds` setting, defaulting to 2.0 seconds.
Changes apply at its next wait without restarting the hub.
