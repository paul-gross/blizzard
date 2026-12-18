---
kind: removed
surfaces: [http-api, cli]
breaking: true
breaks:
  - ConfigDocumentV2
  - RepositoryEntry
  - WorkSourceEntry
upgrade-guide: repositories-and-work-sources-name-only-a-credential
---

Retires version 2 of the configuration document. `POST /api/config/apply` refuses any `version` but 3, a missing one
included, with `422 config_version_retired` naming version 3, and `GET /api/config/export` and
`GET /api/config/schema/{kind}` answer version 3 by default and refuse any other version the same way.
`blizzard hub config export` now prints version 3 by default.

## Upgrade

Carry every kept configuration document onto version 3 before upgrading: `blizzard hub config export --version 3` on the
running hub writes one that declares its credentials and names one from each repository and work source.
