---
kind: added
surfaces: [store]
---

Every tenant now holds its own built-in roles, `guest`, `contributor` and `admin`, and every membership is also recorded
as a grant of that role across the tenant. The upgrade gives each existing tenant its roles and each member their grant,
keeping when and by whom the membership was set, and an invitation records its role's id beside its role. Who may do
what is still read from the memberships, so nobody gains or loses an act, and the release before still reads every
member after a rollback. Reads of former project slugs, work items and their runs narrowed to a set of projects gain the
index they lacked.
