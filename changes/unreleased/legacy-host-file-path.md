---
kind: fixed
surfaces: [cli]
---

A runner host that still holds only the legacy `blizzard-host.toml` now names that file wherever the runner reports its
host file — runner lookup refusals, host ingest declarations, and the refusal when an overriding `host_token` is unknown
to the hub — instead of pointing at a `winter-host.toml` the host does not have. The lease activity list also reads
every lease fact from one store snapshot, so a lease closing mid-read is no longer shown as spawning or listed twice.
