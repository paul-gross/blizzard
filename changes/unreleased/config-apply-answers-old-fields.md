---
kind: changed
surfaces: [http-api, cli]
---

`POST /api/config/apply` now answers a version-2 document's old secret fields as the repository and work-source routes
do. Each repository `secret_name` or work-source `secret` that resolves to a credential answers `Deprecation: true` and
a `warnings` entry, and a real apply records a `config-old-field-used` event for it. A dry run answers the same and
records nothing. `blizzard hub config apply` prints the warnings to stderr. The `warnings` list is still removed in 0.6.
