---
kind: changed
surfaces: [http-api, wire]
---

Every tenant route now checks one verb in one area: across the tenant, or in the project its record, its path or its
body belongs to. A member granted a role in a project acts there with that role's verbs, sees that project's chunks,
findings, proposals, routines, scopes, cadences, questions and decisions in every listing, and gets the `404` of a
record that does not exist for one in a project they do not reach. A `permission_required` refusal keeps its type and
adds `verb` and `area` — `tenant`, `project` when nothing was located yet, a project's slug, or `hub` — and its `detail`
now reads `needs <verb> in <area>`. Declaring a dependency also needs `fleet:view` where the prerequisite is, and a
prerequisite the caller cannot see answers as an unknown chunk. A holder of a built-in role gets the same answer on
every route as before.
