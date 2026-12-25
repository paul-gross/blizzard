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
prerequisite the caller cannot view answers as an unknown chunk, and grouping refuses a fold whose chunk waits on one. A
holder of a built-in role gets the same answer on every route as before, with one exception: a role lacking the verb to
edit a project, reorder its landing order, or link or unlink a work source is now refused `403` for a project that does
not exist too, where it got `404`, since a verb held nowhere is refused before anything is read. A malformed request on
a record that does not exist now answers that record's `404` rather than `422`, as one in a project the caller does not
reach does.
