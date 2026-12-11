---
kind: removed
surfaces: [store]
breaking: true
breaks:
  - repositories.secret_name
  - work_sources.secret_name
  - repositories.credential_id
  - work_sources.credential_id
  - repositories
  - work_sources
upgrade-guide: repositories-and-work-sources-name-only-a-credential
---

Removes the hub store's `repositories.secret_name` and `work_sources.secret_name` columns. Every repository and work
source must name a credential of its own tenant: `credential_id` is required and refers to `credentials`. Moving a
credential to another secret now records one change, on the credential, and no longer a change on each repository and
work source that uses it.

## Upgrade

The migration refuses a store holding a repository or work source, retired ones included, with no credential, a missing
one, or another tenant's, naming each record; name one with `blizzard hub repo edit <slug> --credential` or
`blizzard hub source edit <slug> --credential` on the running release before upgrading. To walk back, run the downgrade
on this release's image first: it fills the secret column from each record's credential.
