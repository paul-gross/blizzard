---
kind: changed
surfaces: [http-api, wire]
---

Applying a configuration document now needs the verb of each change it would make, not `config:edit` for all of it.
`POST /api/config/apply` opens to anyone holding `fleet:view` in any area. A forge, credential, work source, repository,
urgency or setting needs `config:edit`; a project `project:edit`; its links and landing order `link:edit`; a scope or
routine `routine:edit`; and a cadence `cadence:edit`, with `chunk:control` when it promotes its runs. A record left
unchanged needs none. One missing verb writes nothing and answers the new `403` `apply-verbs-needed`, whose `needed`
lists the missing ones by `section`, `key`, `verb` and `area`; it also replaces the refusal of a promoting cadence. For
a caller with neither `fleet:view` nor `config:edit` across the tenant, it lists only the forges, credentials, secrets,
settings, work sources and repositories the document names when the rest cannot be applied either. A member who reaches
only some projects gets the same answer for a hidden project, repository, work source, credential or forge as for one
that does not exist, and an entry naming no project acts in the only project they see. An admin's documents apply as
before.
