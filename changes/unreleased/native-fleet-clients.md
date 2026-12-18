---
kind: added
surfaces: [cli]
---

Each release attaches `winter hub` and `winter runner` as separate downloads for Linux and macOS on x86_64 and ARM64, so
a machine installs only the client it needs, with the Winter launcher and no Python runtime
([install.md](../../docs/install.md#installing-a-fleet-client)). Runner operators can use a host socket or TCP, leased
workers use the connection the runner supplies, and `winter runner start` clears a local pause on a running runner.
