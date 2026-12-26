---
kind: changed
surfaces: [http-api, wire]
---

A member granted a role in some projects only now reads chunks, the queue, the backlog, flows, questions and decisions
as if those projects were all there is. The queue, the backlog and each flow's line number what they see without gaps,
and page to the end of it. A flow omits the turn, verdict, landing and record entries of a chunk they cannot see; a
submission of theirs behind such a chunk shows as waiting, not next. `ChunkSummary`, `ChunkDetail` and the entries of
`GET /api/queue` and `GET /api/backlog` gain `blocked_elsewhere`: true when the chunk waits on one in a project the
caller cannot see, which is neither named nor counted. No chunk, question or decision names a runner, workspace,
environment or host to them: `route`, `runner_id` and `runner_name` are `null`, except a question's `runner_id`, which
is empty, as are an escalation's takeover commands. A member who holds `fleet:view` across the tenant gets the same
answers as before, with `blocked_elsewhere` false.
