---
kind: changed
surfaces: [http-api]
---

A runner or host now checks each person signed in to its pages with the hub again, behind the page, through
`POST /api/fleet/sign-ins/confirm`, so a lost grant is felt without anyone signing in more often: within 15 minutes
while the hub answers, up to an hour after the last confirmation while it cannot be reached, and at its expiry for a
session minted before the upgrade. A refused person's sessions and live streams end for good, a retired runner's or
host's end for everyone, and new verbs take effect at once; the runner's own `[auth]` policy still comes first. A
registered host now reads sessions while the hub is unreachable and before its first answer after a restart. A hub
without the route leaves sessions as they were. `auth.session_seconds` keeps its meaning and its default.
