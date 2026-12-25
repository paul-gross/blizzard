---
kind: changed
surfaces: [http-api, wire]
---

A member whose role covers only some projects now receives, on the hub's event stream, exactly the frames that touch
those projects: a queue change reaches them when a chunk of theirs moved, and never when only another project's did.
Their frames carry random event ids, name no runner and omit an event's row `key`. A `Last-Event-ID` that is a number
gets them the same replay whatever the number. Changing a member's role, or revoking it, ends that person's open streams
in the tenant, so a client reconnects with what the person may now see. Completing or reopening a chunk also sends
`chunk-changed` for each chunk that depends on it. A member who sees the whole tenant keeps numeric ids and whole
payloads.
