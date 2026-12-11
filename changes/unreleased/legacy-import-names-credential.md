---
kind: fixed
surfaces: [cli]
---

`blizzard hub config import-legacy` now names a `github.token` credential on every repository and work source it writes,
so an imported record no longer shows no credential. It reuses the credential reading the record's secret on its forge,
or creates one shared by every record with that forge and secret, and refuses the import when that credential is
retired.
