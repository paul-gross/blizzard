---
kind: changed
surfaces: [http-api, board]
---

Guests now see the backlog: `GET /api/backlog` takes `fleet:view`, so anyone who can see the fleet reads it in its
order, and the board shows it to them. Reordering it still takes `queue:reorder`.

Each act now asks for the verb that names it, with each deprecated project-less route the same as the route it replaces:
grouping chunks takes `chunk:control`; creating a work item `chunk:ingest`; accepting, passing on, editing, or creating
a garden proposal and settling a finding `garden:triage`; writing a routine or a scope `routine:edit`; writing a cadence
`cadence:edit`; linking a work source or repository to a project, editing or removing a link, a project's landing order,
and a link's checks `link:edit`; creating or editing a project and its workspace checks `project:edit`; and adding a
host, renewing its token, and placing a runner under it or taking it out `runner:add`. The board shows each control by
the same verb. `admin` and `contributor` can do exactly what they could, and applying a configuration file still takes
`config:edit`.
