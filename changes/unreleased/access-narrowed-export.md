---
kind: changed
surfaces: [http-api, wire, cli]
---

A member granted a role in some projects only now exports the configuration and reads its changes, which were refused
`403` before. Their export holds those projects, what they link and every urgency. It names no forge or credential, and
a new `omitted` field names the sections left empty: `forges`, `credentials`, `secrets` and `settings`. Applying a
document that carries `omitted` is refused `422` with the type `partial_export`. Their changes, events, activity and
spend cover only those projects. An event or activity row gives them no `runner_id` or `runner_name`; an event has a
`null` `detail`, and an empty `message` when a runner wrote it or it could name a host, a forge or a credential. A row
naming no project or chunk, and `GET /api/events?runner_id=`, need `fleet:view` across the tenant. Analytics and
transcripts, streams included, cover the projects they hold `transcript:read` in, and analytics that name no project are
no longer refused. A member who holds these verbs across the tenant gets the same answers as before.
