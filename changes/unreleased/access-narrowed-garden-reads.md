---
kind: changed
surfaces: [http-api, wire, cli]
---

A member granted a role in some projects only now reads findings, garden proposals, routines, scopes, cadences, their
errands and runs through reads kept to those projects. A routine's baselines count only those projects' landings, a page
of findings or proposals is no longer cut short by rows they cannot see, and a finding superseded by one they cannot see
has a `null` `superseded_by`. An escalated run gives them empty takeover commands, which `winter hub run get` leaves
out. A view that names no project reads the only project they view. A member who holds `fleet:view` across the tenant
gets the same answers as before.
