---
kind: added
surfaces: [config]
---

A runner host has two new live settings: `workers.hung_after_seconds` (default 3600), how long a worker may stay silent
before it counts as hung and the runner stops and retries it, and `workers.no_progress_after_seconds` (default 900), how
long a live worker may go without progress before one warning. A host refuses a hung cutoff at or above its
`retention.heartbeat_days` window.
