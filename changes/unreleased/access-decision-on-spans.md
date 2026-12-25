---
kind: added
surfaces: [trace]
---

With platform spans on, the hub stamps each person's request to a tenant's route with `blizzard.verb`, the verb its
access check judged, and `blizzard.allowed`, false for a verb the caller lacks and for a record hidden from them.
`blizzard.automation_identity` is reserved for the name of the automation identity a caller acts as; none exists yet, so
no span carries it. None of the three names the person.
