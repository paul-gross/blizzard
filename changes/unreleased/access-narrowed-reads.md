---
kind: changed
surfaces: [http-api, wire]
---

A member granted a role in some projects only now reads projects, their links and checks, work items, work sources,
repositories and urgency counts through reads kept to those projects. They can list the work sources and repositories
those projects link, every graph and every urgency, which were refused `403` before. A source or repository none of
their projects links answers `404`, like one that does not exist. Each listed source has `null` forge and credential
fields, each listed repository has empty ones, and an urgency's `open_chunks` counts only those projects' chunks. A work
item the fleet filed gives them no `runner_id` or `runner_name`, and no `chunk_id` for a chunk they cannot see. An item
whose source cannot be read says only that, not why. Forges, credentials, secret names, hosts, runners, subscriptions,
settings, the environment timeline and a runner's next claim still need `fleet:view` across the tenant. A member who
holds it there gets the same answers as before.
