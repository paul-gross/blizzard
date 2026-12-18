---
kind: added
surfaces: [config]
---

A runner host has two new live settings: `hub_timeout_seconds` (default 30), the timeout on each of a runner loop's
calls to the hub, and `shutdown_drain_seconds` (default 60), how long a graceful shutdown or a pause waits for an
interrupted worker before killing it. A host that raises the drain past the default also raises its service manager's
stop timeout.
