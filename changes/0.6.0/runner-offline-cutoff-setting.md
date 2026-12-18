---
kind: added
surfaces: [config]
---

Adds the hub setting `runner_offline_after_seconds`, default 300: how long since the hub last heard from a runner, or a
host, it still reads online. A contact after the cutoff counts as a reconnect. It is a live setting, so an edit through
the admin settings takes effect on the next request with no restart.
