---
kind: changed
surfaces: [http-api]
breaking: true
breaks:
  - ConfigDocumentV2.cadences
  - ConfigDocumentV2.settings
  - ConfigDocumentV2.urgencies
  - ConfigDocumentV2.urgency_order
  - ProjectDocument.repository_branches
  - RepositoryEntry.allow_no_ci
  - RoutineEntry.default_urgency
  - RoutineEntry.slug
---

A version-2 configuration document gains the `cadences`, `settings`, `urgencies` and `urgency_order` sections, a project
entry's `repository_branches`, a repository entry's `allow_no_ci`, and a routine entry's `slug` and `default_urgency`.
Its schema forbids unknown properties, so `GET /api/config/export` now answers with properties a client validating
against 0.4's schema refuses.

## Upgrade

Validate an exported configuration document against the upgraded hub's schema, `GET /api/config/schema/{kind}`, or stop
validating it with unknown properties forbidden. `blizzard hub config export` and `apply` need no change.
