---
kind: removed
surfaces: [http-api, wire, cli]
breaking: true
breaks:
  - OldFieldWarning
  - RepositorySummary.warnings
  - WorkSourceSummary.warnings
retires: deprecate-record-warnings
upgrade-guide: repository-and-work-source-warnings-removed
---

The repository and work-source responses no longer carry `warnings`, which was always empty.

## Upgrade

Stop reading `warnings` from a repository or work-source response. A 0.6 `winter hub` client's `repo` and `source` verbs
fail against a 0.7 hub, since they require the field in the summary they read: upgrade the client with the hub.
