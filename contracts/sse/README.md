# SSE frame contract

The golden corpus for both daemons' `GET /api/events/stream` frame shapes. Two scopes, each self-contained: the **hub**
scope at this directory's top level — `manifest.json` lists the eleven frame kinds the hub emits
(`winter_fleet.hub.events.broker`) plus the framing constants — and the **runner** scope at `runner/`, structured
identically: its own `manifest.json` lists the six frame kinds the runner emits (`winter_fleet.runner.events.broker`)
plus its own framing constants, `reserved_comment` included — each daemon's stream opens with its own name. In both
scopes, each `<kind>.json` holds the named cases for that kind — the exact JSON payload object the owning daemon emits
for that call.

The runner scope is the runner host's one stream, carrying every runner it serves: each runner-scoped frame —
`lease-changed`, `ask-changed`, `escalation-changed`, `takeover-changed`, and `fact-changed` — carries `runner_id`, its
runner's hub-minted id, so a consumer routes it to that runner's state; `environment-changed` is the host's own and
carries none.

Both the Python producer-side contract test (`tests/component/wire/test_sse_contract.py`) and the TypeScript
consumer-side contract spec (`web/projects/fleet/src/lib/sse/sse-contract.spec.ts`) read these same files directly, over
both scopes — there is no per-side copy. Moving a golden reddens whichever side has not caught up to the change;
changing a side's shape without moving the golden reddens that side.

## Compatibility

A frame kind or payload field a supported release carries cannot be removed except as `bzh:released-surface-additive`
and [`docs/versioning.md`](../../docs/versioning.md) allow; `winter-fleet-compat` holds both scopes to it. A consumer
ignores unknown `event:` kinds and unknown payload fields, which is what makes an added kind or field additive.
`manifest.json` may list a `deprecated` array of `<kind>` and `<kind>.<field>` entries.

## Frame semantics

- **Absent is not the same as null, and both are load-bearing.** An optional field is omitted from the payload when it
  does not apply; the hub's `event-logged` and the runner's `fact-changed` each carry a `chunk_id` that is deliberately
  emitted as a present `null` (a runner-scoped hub event, or a runner-wide fact with no chunk) rather than omitted. A
  golden's use of one or the other is exact and both sides must honor it.
- **Comment frames carry no `data:` line and are never surfaced as events** — the reserved open-of-stream comment and
  the periodic keepalive comment, both named in `manifest.json`.
- **`id` is the reconnect cursor, and monotonic** (`Last-Event-ID`); it is not part of any golden payload, since it is
  assigned per-broadcast rather than per-kind.
- **A hub viewer who sees only some projects gets a narrowed stream**: only the frames touching those projects, each
  under a random `id` rather than a number, with `runner_id`, `runner_name` and `key` omitted. `Last-Event-ID` resumes
  from such an `id`; a number is unknown there, and replays the ring like any unknown id. Every golden is the payload of
  a viewer who sees the whole tenant.
- **`?from=latest` joins at the latest event**: the stream skips the replay ring and sends exactly the events published
  after its subscription registered. A readable `Last-Event-ID` at or below the latest id still wins, so an
  `EventSource` reconnect resumes; a missing, malformed, or past-latest one joins at the latest. An unknown `from`
  value, or `from=latest` with `?last_event_id=`, answers `422` before the stream opens. A stream without `from` replays
  the ring as before.
