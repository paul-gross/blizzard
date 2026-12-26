# Chunk control verbs

The chunk-level control verbs split by what they do to the claim: `chunk pause` and `chunk restart` keep it, `detach`
gives it away, and `stop` and `chunk done` end it for good — `stop` as an abandonment, `chunk done` as a
hand-completion. `detach`, `stop`, and `chunk done` all give the claim away or end it, differing in whether the chunk
can be reclaimed afterward and whether it ends `stopped` or `done`. `chunk delete` sits on none of the three: it is
gated by the chunk's status rather than by what happens to a claim, reachable only at `not_ready` or unclaimed `ready` —
a chunk in that unacquired set holds no claim to keep, give away, or end in the first place.

Every chunk control verb's full CLI contract lives in its own `winter hub chunk <verb> --help`; the facts here are the
cross-verb distinctions the help text does not draw.

## Pause and resume

`chunk pause`, or Pause in the ⋯ actions menu of the board's chunk detail, targets one chunk. During a shell step, the
runner cancels the current command and skips the remaining launches. It keeps the workspace. On resume, an interrupted
list can run again from the beginning; a saved result is delivered instead. See
[interrupted checks](../runner-checks.md#recover-interrupted-checks).

During an agent step on a live claim the runner interrupts that chunk's worker but keeps the claim — lease, route,
epoch, held environments, and retry budget all survive; only the process ends. The worker gets a brief grace period to
wind down on its own, the same one a graceful restart's drain gives, so it can still write its own usage record before
exiting; only a survivor past that grace period is force-stopped, and the paused generation's usage is recorded when the
chunk resumes, just as a drained worker's is. A pause never waits inside a tick: the park lands on the tick that
discovers the pause, and the process is checked on the ticks after. Pause is also allowed on a still-unclaimed `ready`
chunk, where it holds the chunk out of the queue: the chunk derives `paused` and FILL skips it until resumed. Pause is
refused (409) on a `done`, `stopped`, or `delivering` chunk, and deliberately allowed on `waiting_on_human` and
`needs_human` — it is a broad lever.

A pause-parked chunk still occupies an agent slot: FILL claims only into open slots, and a `chunk pause` deliberately
keeps the lease active with environments held warm for the in-place resume, so a paused lease counts against the
runner's agent cap — `[[runner]] agents` — exactly like a running one — pause enough chunks on one runner and it
silently stops claiming new work, with nothing beyond the pause's own log line saying why; `detach`, `stop`, and `done`
each free the slot immediately.

A chunk both paused and parked on an open question derives `waiting_on_human` first, so the board chip reads
`waiting_on_human`, not `paused`, until the question is answered — but the pause fact survives (answering never
un-pauses), so once answered the chunk derives `paused` and stays parked; the detail dock reads the pause fact itself
and offers Resume throughout, and `chunk resume` is what actually lets the chunk go.

`chunk resume` respawns a parked session in place under the unchanged lease, epoch, and session id, consuming no retry;
a still-unclaimed chunk just re-derives `ready` and rejoins the queue; resuming an already-running chunk is a harmless
no-op.

## Detach

`chunk detach`, or the board's Detach control — both reach `POST /api/chunks/{id}/detach` — gives the claim away: the
route is released, every held environment freed, the lease closed, and the chunk stays at its node, its status
re-deriving from its remaining facts — `ready`, claimable by any runner, only when nothing else holds it; a live worker
is abandoned along with everything else, not merely killed-and-kept.

Detach is not requeue: no supersession fact is recorded and no epoch bumps, so a `needs_human` chunk detached this way
is still `needs_human` afterward — only the route is gone; detach is refused (409) when there is no live route left to
release.

## Notes to later sessions

`decision resolve`, `chunk requeue`, and `chunk restart` each take an optional `--note <text>`, and their endpoints an
optional `note` field: `POST /api/decisions/{id}/resolutions`, `POST /api/chunks/{id}/restart`, and
`POST /api/chunks/{id}/requeues`, whose body is optional — sent with no body, requeue behaves as it always has. A note
binds every later session on the chunk the way an answer to an ask does. A blank note counts as no note, and leaving one
out changes nothing about the verb. `GET /api/chunks/{id}` carries each note back: `resolutions` lists the chunk's gate
resolutions — node, epoch, choice, who and when — `requeues` its hub requeues with who requeued, and `restarts` its
restarts, each with its `note`. A resolve that loses the race drops its note along with its choice.

`winter runner requeue <chunk> --note <text>` leaves a note the same way when a runner hands back a needs_human chunk it
holds. The runner sends the note to the hub with its own requeue, and `GET /api/chunks/{id}` carries it back under
`runner_requeues`, recorded under the runner's name rather than a person's. The note is not a hub requeue, so it never
shows in `requeues`. A runner requeue that is already pending changes nothing and drops its note.

The default worker instructions make answers and notes binding on later scope, acceptance, and verdict. In the packaged
advanced-development-workflow, you can explicitly accept a named verification failure or waive a check's execution,
including a manual check. State the exception's scope: accepting one baseline failure does not waive a new or unrelated
failure, or verification of newly changed behavior. The report still records the actual failed or not-run result; an
exception does not turn it into a pass. An unanswered question grants no exception. These instructions govern worker
judgement, not mechanical check-gate enforcement.

## Restart

`chunk restart [--to-graph <graph>] [--node <name>]` is CLI/API only (`POST /api/chunks/{id}/restart`): it forces the
chunk onto a node now, on a freshly minted session — the hub records the move at a bumped epoch, and the holding runner
tears the running attempt down on its next tick and re-enters the named node with clean context. The bumped epoch, not
the kill, is restart's guarantee: a completion the displaced worker submits afterward is rejected as stale rather than
advancing the chunk.

pause and restart are the two verbs that halt a live worker while keeping the claim, differing in what survives of the
attempt: pause keeps lease, epoch, and session so the resume lands in place; restart discards all three so the re-entry
starts clean. restart keeps the claim: route, tenure, and held environments survive, so the re-entry lands in the same
worktree with the work on disk and the superseded step's artifacts readable — and like pause, no retry is consumed, so
restarting a thrashing step repeatedly never escalates the chunk being rescued.

The re-entry is stamped by the target graph's declarations — its `sessions:` model, effort, compaction window, and
harness set — which is the point: a chunk thrashing under a stale window moves onto the fixed mint and re-enters under
it immediately, with no node-step run to manufacture a transition. Whatever parked the chunk goes with a restart: an
open ask is answered with a fixed system answer, an open gate decision closed, an open escalation superseded — nothing
is left to re-park it at a node it no longer occupies. When the target is a graph-declared human gate, the restart opens
one new decision at its new epoch, even when it restarts the gate itself. Resolve the new decision; the earlier visit's
resolution cannot advance it.

`--node` defaults to the chunk's current node — the common case, restarting a thrashing step; on a chunk that has never
moved, the default is the entry node of whichever graph the move lands on. Like stop and unlike detach, restart needs no
live route: an unclaimed `ready` or `not_ready` chunk moves too, re-entering the queue at the target node, the next
claim's envelope carrying the move.

restart is refused (409) when the chunk is `done` or `stopped`, when `--node` names no node on the graph the move lands
on, or when — with no node named — the chunk stands on a node that graph no longer carries: the position is refused,
never silently rewound to the entry node.

`--to-graph` moves the chunk onto another graph in the same breath, recording two facts in one store write — a migration
for the cross-graph re-pin (re-pinning stays migration's job) and the restart for the forced clean re-entry — plus
superseding, in that same write, any standing `intended_migration` the chunk carried. With `--to-graph`, `--node` names
a node on the target graph; omitted, the chunk's current node name is matched onto the target the way an auto migration
lands, and a failed match is refused (409) rather than rewound to the target's entry — only a chunk that has never moved
lands on the entry, since it stands on nowhere. A restart target that is unknown (404 — a name whose every mint is
retired reads unknown), retired-and-named-by-id (409), or equal to the chunk's current pin (409 — use plain restart) is
refused, and every refusal writes nothing.

restart is not migrate: `chunk migrate` ([chunk-operations/migration.md](./chunk-operations/migration.md)) records a
standing intent — inspectable in `chunk show`, overwritable, cancelable, consulted only at the chunk's next transition,
interrupting nothing in flight — while `chunk restart` performs an event already done when the call returns; both cross
graphs, they differ in when, and `restart --to-graph` is the one that does not wait for a transition the operator would
have to manufacture.

A restart into a standing `chunk pause` does not resume it: the runner checks the pause fact ahead of the restart-resume
path ([recovery.md](./recovery.md)), so a chunk still paused when the runner comes back is re-parked, not respawned —
the claim kept exactly as if the pause had landed on a live tick. Of the brakes, only the per-chunk pause outranks a
restart: a paused chunk parks and honors the move on the tick after the pause lifts; the hub's runner brake does nothing
to a restart (it gates new claims only, so the teardown and re-entry proceed); the runner's local brake kills and closes
the fenced-out worker at once, and defers only the re-entry — a spawn, and the local brake starts no processes — until
the first tick past the brake.

Restarting an escalated chunk clears the hub-side row immediately — the chunk leaves the needs-human feed — but the
runner that raised it keeps listing it in `runner status` and its panel until something terminal happens to the chunk,
the same lag stop has.

"Restart" has two unrelated senses: `chunk restart` is the operator verb aimed at one chunk, while a daemon restart —
`systemctl restart` of the runner process, and the restart-resume that re-attaches its in-flight sessions — moves no
chunk anywhere and is never issued at a chunk ([runner-doors.md](./runner-doors.md) owns it).

## Stop and done

`stopped` records that an operator ended the chunk without it delivering; `done` records that it finished — either the
graph reached its reserved terminal (`to: done`; in the shipped graphs, the retrospective node's recorded choice) or an
operator hand-completed it, no graph cooperation needed.

A graph choice may also point at the reserved target `escalate` (`to: escalate`) instead of `done`: taking it records no
transition and parks the chunk `needs_human` with an `escalate-choice` escalation, on the node whose choice was taken —
by a worker's judgement or a gate's resolution. Requeue the chunk to re-run that node from the start, with a note that
settles what led to the escalation; stop it to end it. It is legal on runner nodes only.

At a graph-declared human gate no worker re-runs. The requeue opens a new decision, and the chunk waits
`waiting_on_human` until you resolve it with `decision resolve` or on the board; the escalated decision's resolution
cannot advance it. A visit with another decision still unused gets no second one: an unresolved one keeps waiting, and
one resolved but not yet carried out sends the chunk to the queue for a runner to carry. A gate your runner
configuration imposes on a worker node is different: a requeue re-runs the worker there.

`chunk stop` is CLI/API only (`POST /api/chunks/{id}/stop`) — no board control, unlike Pause, Detach, and Complete. stop
is refused (409) only on a chunk already `done` or `stopped`; it is not retroactive un-delivery and not a lever for
clearing a `delivering`, `waiting_on_human`, or `needs_human` chunk back to fresh — only for ending it.

stop does both halves of what pause and detach each do half of: it writes the `chunk.stopped` fact and releases any live
route, the holding runner freeing the environments on its next tick — no separate detach needed; unlike detach, a live
route is not required, so stop is allowed on `not_ready`, `ready`, and already-detached chunks alike.

Stopping an escalated chunk closes its escalation (reaching `done` does the same): the chunk leaves the critical
needs-human feed and the holding runner drops it from `winter runner status` and its panel on the next PULL — taking the
composed resume command for the parked session with it.

`chunk done`, or the board's Complete control (`POST /api/chunks/{id}/complete`, gated by `CHUNK_CONTROL` like every
control verb here), writes its own `chunk.completed` fact — a hand-completion, not a synthetic reading of another fact —
reachable from any non-done status, including `stopped`. It is idempotent, not refused: completing an already-done chunk
writes no second fact and is not a 409 — deliberately asymmetric with stop, which stays refused on a `done` or `stopped`
chunk.

`chunk done` releases any live route in the same store transaction as the fact write, exactly as stop does, closes
`completed` each of the chunk's flow submissions waiting its turn (one mid-turn closes at its turn's end), and enqueues
a close intent per still-open work-item ref in that same transaction (`enqueue_close_intents`) — hand-completing closes
out the chunk's issue the way landing would, once the drain sweep retires it.

The `chunk.stopped` fact is irreversible — there is no un-stop — but no longer the guaranteed last word: an operator can
still complete the chunk afterward, and the derived status then reads `done`. Between a `chunk.stopped` and a
`chunk.completed` fact on one chunk, the derived status favors whichever was recorded later, a tie going to the
completion — so a chunk stopped and then hand-completed reads `done`. Work landed by hand outside the fleet no longer
has to end at `stopped`: stop the chunk, confirm the work landed, then `chunk done` marks it done — but there is no
un-stop and no un-complete, so a chunk reading `done` by either path stays there.

## Delete

`chunk delete <chunk_id>` (`winter hub chunk delete <chunk_id> [--yes]`), the board's confirmed Delete control in the
chunk dock's header's `⋯` overflow menu — beside Complete — on any `not_ready` or `ready` chunk, or
`DELETE /api/chunks/{chunk_id}` (gated by `CHUNK_CONTROL` like every control verb here) — deletes a chunk gated on the
same unacquired predicate `chunk group` requires of every chunk it folds away: `not_ready` or unclaimed `ready`.

Delete is refused (409) at every other status, `paused` included. This is a status gate, not a claim-liveness one, so it
differs from pause or stop's own guards: delete never asks whether a runner holds the chunk, only whether the chunk's
own status sits in that unacquired set — a still-unclaimed chunk that has been paused is refused all the same, on status
alone.

Delete is also refused (409) when the chunk is a standing prerequisite for another chunk — the refusal names the
dependents, writing those you cannot see as "a chunk in another project". Deleting a *dependent* chunk instead is unaffected: it still succeeds, and releases that chunk's own
outgoing standing edges as part of the same delete write.

Deleting a chunk atomically withdraws every open hub-owned item it holds; items from configured forge sources are left
untouched. Withdrawing a hub item deletes its unacquired holder chunk rather than refusing the withdrawal
([work-sources.md](./work-sources.md#hub-owned-items) owns the withdrawal route's guards and race behavior).

Delete is irreversible — there is no un-delete — and, like stop, needs no live route: an unclaimed `not_ready` or
`ready` chunk has none to release.

## Runner-level brakes

The two runner-level brakes — the hub brake (`winter hub runner pause`/`resume`) and the runner's own local brake
(`runner pause`/`start`, or the runner panel's control; [runner-doors.md](./runner-doors.md)) — are per-runner, not
per-chunk, and neither kills any worker: the hub brake stops only new claims, the local brake additionally blocks every
other spawn site (restart-resume, answer-resume, requeue respawn) but never a worker already running; the one exception
is a restart's fenced-out worker, which is killed at once (see [Restart](#restart)).

A usage limit is no brake: it holds the usage-limit floor of the subscription the runner spends — every runner of the
host spending it — or, for a runner naming none, that runner's own floor, until a sample shows the window open or its
reset passes. `winter runner clear-floor` opens it sooner, beside `pause` and `start` and taking `--by` as they do, and
names exactly one target: `--subscription <slug>` clears that subscription's floor through
`POST /api/host/subscriptions/{slug}/floor/clear` (`404` for a slug the host does not declare), and `--runner <id>`
clears the floor of a runner naming no subscription through its `POST /api/runner/floor/clear`. A runner that spends a
subscription refuses `--runner` with a `409` naming the slug to clear instead. A clear sets aside only the holds
standing when it was made: a limit met again afterwards holds the floor again. It touches no brake — `start` still owns
those.

`winter runner status` prints `throttle:` immediately after the brake, beside its later `gates:` line. It names the
state (`braked`, `declining`, or `admitting`), each declining throttle, the floor's subscription or runner target,
answer, hold (a usage-limit mark's hold names the lease that met the limit) and reset/grace or hand clear, configured
levers, and the `on_decline` and `on_usage_limit` choices. A braked runner still shows its floor answer. The runner
panel's `/host` rows show the same throttle reading without a clear control; follow a runner's name to
`/machine/<runner-id>` to inspect it and clear a held floor. The confirmation names every runner spending a
subscription, or the sole runner when it names no subscription.

### A timed host's interval

A timed host — the default, `loop = "timed"` — runs each runner's tick and its own pass every `tick_seconds` seconds,
set at the top level of `winter-host.toml` and 30 when the file states none. Each wait is counted from the end of one
pass to the start of the next, so a pass that runs long is followed by the whole interval. The file seeds the key into
the host's settings record, and from then on it is live: change it with
`winter runner settings set tick_seconds
<seconds> --host`, and every timed driver re-reads it at once rather than
finishing its current wait ([the host's settings](./runner-settings.md#the-hosts-settings)).

### Stepping a host

A host started with `loop = "stepped"` in `winter-host.toml`, or with `winter-fleet runner host --loop stepped` for one
run, starts no timer: no runner ticks, the host's own pass does not run, and no trace sweep runs. Everything else is as
on a timed host. The local API is served, startup marks the sessions a crash left behind and reports the host once,
workers a pass spawned keep running between passes, and shutdown marks the in-flight leases as before. A pass runs only
when you ask for one:

- `POST /runners/{runner_id}/api/ticks` runs one tick of that runner, every phase a timed tick runs, then one trace
  sweep when tracing is on.
- `POST /api/host/ticks` runs one pass of the host's own work: registration, credential renewal, usage sampling and the
  lane drain.

Each answers `200` once the pass has finished, with its `started_at`, `finished_at` and `outcome` — `completed`, or
`failed` with the fault's `error`. A second request that arrives while a pass of the same runner is running, timed or
requested, answers `409` with `{"code": "tick_in_progress"}` at once; the host's own pass has a lock of its own. Both
routes serve a timed host too. They are free over `host.sock` and gated over TCP when the hub offers an IdP, as the
runner's brake is.

### Retire and reinstate

`winter hub runner retire <runner_id>` takes a runner out of service for good: it revokes the runner's token, hides it
from `runner list` and the board's fleet views, and refuses every call the runner makes to the hub. With its token
revoked, each call gets a `401`. Only a token an enroll minted in a race with the retire still resolves, and the hub
refuses its calls with a `403` — a claim gets the same `403` denial a paused runner gets. Federation through the runner
stops too: `/api/auth/authorize` with the runner's client and a redirect URI it registered returns a `403`. The runner's
registration and every fact attributed to it stay, so chunk history, transcripts, and events keep naming it by its id
and latest name. `runner list --all` (and the board's "show retired" chip) shows retired runners marked with when and by
whom — the signed-in caller who retired it.

A runner still holding chunks refuses the retire with a `409` naming each held chunk and its environments. `--force`
records the retirement and then releases every held route through the same path `chunk detach` uses, so each chunk
re-derives `ready` for any runner. Re-running `retire` on an already-retired runner writes no second fact and finishes
any release a crash interrupted.

Finished chunks don't count as held. A chunk that already reached a terminal status never blocks a plain `retire`, and
`--force` leaves it as it is.

Stop the runner process too. The hub refuses a retired runner's calls, so it never learns that its routes were released,
and its local worktrees stay held until the process stops.

`winter hub runner reinstate <runner_id>` records the reversal. It first releases any chunk the retirement left held — a
retire a crash stopped before its releases — so each re-derives `ready`, as the retire would have. The runner stays
unenrolled — `reinstate` revokes any token an enroll that raced the retire left, in the same step as the reversal — so
run `enroll` next, and give the token it prints to the runner's host with `winter runner token set`
([runner-auth.md](./runner-auth.md#the-hosts-token-store)); `enroll` on a retired runner refuses with a `409`.
`reinstate` on a runner that is not retired is a `409`, and so is `reinstate` on a runner still under a retired host:
release it from that host first (`winter hub runner-host release <host_id> <runner_id>`,
[runner-auth.md](./runner-auth.md#hosts)), and it is reinstated standing alone. When another retire or reinstate of the
runner lands while `retire` — a re-run included — or `reinstate` is deciding, the verb answers `409`: it revokes no
token the runner was enrolled with since and releases no chunk it claimed since. The `409` can follow partial progress,
which stays: a `retire` keeps the fact, the revocation and any release it wrote before the refusal, and a `reinstate`
the releases it wrote ahead of its refused fact; the fact and its revocation stay together, so a refused fact revokes
nothing. Running the verb again picks up from the current state. All three verbs need the `runner:retire` permission
([runner-auth.md](./runner-auth.md#revocation)).

A running host refuses `winter runner token set` for a runner whose hub refused its token as retired, with a `409`
`runner_retired`. On a stopped host `winter-fleet runner token set` cannot tell, and seals the token regardless; its
next start reports the runner retired as before.

## Runner gates

A runner can hold named nodes for a human decision. Set `gates` in its toml, or `WR_GATES` as a comma-separated list of
node names, and restart the runner. When the runner finishes an agent step at a named node it submits a decision instead
of a transition, and the chunk waits for a person. Only the runner enforces its gates; the hub never reads them to route
or claim. A chunk detached or released at a gate keeps its decision; the next runner to claim it carries the decision
on, whatever its own `gates` are, without rerunning the step.

The runner reports its gates on every registration, so they show in two places:

- the Fleet tab's runner rows, as a "Gates:" badge row beside the harness badges;
- the runner's row on the runner panel's host page.

Shell steps cannot submit decisions. If no non-retired graph runs a named node as an agent step, the hub flags the gate
as "not enforceable" at registration and on each registry read (`GET /api/runners` and `GET /api/runners/{id}`). The
Gates badges on the Fleet tab and runner Host page show the reason beside the node name:

- `shell-executed`: every runner step with that name is a shell step, even if the hub also uses the name.
- `hub-executed`: only the hub executes nodes with that name.
- `unknown-node`: no non-retired graph has that name.

The hub accepts the gate. Adding an agent step with the same name in any non-retired graph clears the flag on the next
read.

An open gate decision shows wherever a waiting chunk does, derived from the decision rather than from the registration:

- the board rail's Open gates section, which lists every open gate fleet-wide with its node, origin, and choices;
- a `gate` marker on the board card of a chunk with an open gate, and a `gate` pill in the mobile "Needs you" list;
- the Gate panel of a waiting chunk, which reads "gated by runner `R-XXXX.<name>` (runner config)" — the runner's
  compact id and name — or "declared by the graph" when the graph made the node human-judged. On a runner-configured
  gate the panel also lists the step's check results, each as its command and pass or red. Resolving to a choice that
  requires green checks while one is red is accepted and recorded as an override, and the panel marks such a choice. A
  note field above the choices sends an optional note with whichever choice is picked; a blank field sends none;
- the resolved line that replaces the Gate panel's choices once someone resolves it, "`<choice>` by `<who>`, `<when>`",
  until the runner records the transition, noting an override when there was one, with the resolution's note beneath it
  when there is one. A resolve that loses the race to another person shows the same line.

`winter runner status` prints a `gates:` line too, which reads from the runner's own configuration and so works with the
hub unreachable. It annotates each gate the hub flagged, as in `deliver (not enforceable: hub-executed)`, using the
answer to the runner's latest registration; until a hub has answered, no gate is annotated.

Right after the open asks, `status` lists a `gate decisions (N)` section: each unresolved decision this runner's gates
imposed, with its chunk, node, and the time it parked. The hub holds those decisions, so the section needs it; when the
read is refused it reads `gate decisions: unavailable — <words>`, the refusal in its own words with its problem type
after them, and the rest of `status` still renders.

A runner that predates gate reporting shows none until it is redeployed.
