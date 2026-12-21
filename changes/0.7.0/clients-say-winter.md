---
kind: changed
surfaces: [cli]
---

`winter hub` and `winter runner` now report a failed trace send as `winter: trace send failed`, and `winter runner`'s
help names Winter Fleet's system artifacts and `winter-host.toml`. A hub refusing a request whose `X-Winter-Tenant` and
deprecated `X-Blizzard-Tenant` name different tenants now says so, naming both headers.
