---
kind: removed
surfaces: [http-api, cli]
retires: deprecate-repository-secret-fields
breaking: true
breaks:
  - RepositoryCreateRequest.secret_name
  - RepositoryPatchRequest.secret_name
  - RepositorySummary.secret_name
  - WorkSourceCreateRequest.secret
  - WorkSourcePatchRequest.secret
  - WorkSourceSummary.secret
  - hub repo create --secret
  - hub repo edit --secret
  - hub source create --secret
  - hub source edit --secret
  - hub source edit --clear
upgrade-guide: repositories-and-work-sources-name-only-a-credential
---

A repository and a work source name how they authenticate with `credential` alone. `secret_name` on a repository and
`secret` on a work source leave the requests and responses; a write that sends one is refused
`422 field_moved_to_credential` at the field, and a create naming no credential is refused at `credential`.
`blizzard hub repo` and `blizzard hub source` lose `--secret`, and `blizzard hub source edit` loses `--clear`.

## Upgrade

Name each record's credential with `credential` or `--credential`, and read `credential_id`, `credential_slug` and
`credential_name` in place of the secret. A 0.5 CLI's `blizzard hub repo` verbs fail against this hub, since they
require `secret_name` in the repository they read; upgrade the CLI with the hub.
