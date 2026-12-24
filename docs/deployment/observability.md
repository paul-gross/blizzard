# Observability

## The operational event log

The hub owns a durable, append-only, typed operational event log — the place that says why a chunk is stuck when its
status only says that it is. Severities are a closed set — info, warning, critical — each row carrying its severity as a
badge. The log has no rotation policy.

The runner emits failure events on the same durable store-and-forward path completions ride — non-clean worker exits,
failed captured spawn, push, or environment-prep commands, reaped, abandoned, or escalated attempts — and the hub folds
each into the log. The hub emits its own events for failures only it sees, chief among them
`hub-node-unroutable-outcome` (critical): a hub node's pass answered a choice no authored edge routes, so nothing routes
the chunk on. The hub records it once per node visit and escalates the chunk at once, cause `unroutable-outcome`, naming
the node and the choice; it never takes the pass again. Only a stored version minted before mint required every edge can
answer one. The remedy is moving the chunk onto a graph that routes the choice. The work-item closure events are also
the hub's — [work-sources.md](./work-sources.md) owns them.

`hub-action-missing` (critical): a chunk stands at a hub node that names no action, one whose stored `run:` command the
upgrade could not carry onto an action. The hub escalates the chunk once, cause `hub-action-missing`, naming the node
and the stored command, whether the chunk reaches the node, a hub-advance poll finds it there, or it stood there when
the hub booted. The hub never runs the command. The remedy is moving the chunk onto a graph whose node names an action,
with `chunk restart --to-graph` ([control-verbs.md](./control-verbs.md#restart)), or stopping it.

`hub-action-overran` (warning): a hub node's action pass ran past its bound, the node's
[`action_timeout_seconds`](./graph-node-keys.md#action_timeout_seconds), else `action_pass_seconds`
([install.md](./install.md#configuration-and-credentials)). A pass cancelled at its next wait answered `pending` where
its action can wait, so the node's poll timeout still decides when waiting has gone on too long, and its failure choice
where it cannot. A pass still running thirty seconds past the bound is cut off: its turn ends `cut-off`, nothing routes
the chunk, and it keeps its place for its next turn. A node that keeps reaching the bound is one whose forge is slow or
unreachable; the remedy is that forge, or a larger bound. `action_pass_seconds` reaches only a node with no
`action_timeout_seconds` of its own. A node's own is fixed in its minted graph: mint a graph with a larger one and move
the chunk onto it with `chunk restart --to-graph` ([control-verbs.md](./control-verbs.md#restart)).

A visit cut off at its deadline on as many turns in a row as its stuck threshold escalates, cause `hub-action-stuck`, at
the start of its next turn, before the hub takes another pass; a turn a hub restart interrupted neither counts nor
resets the run. The threshold is the node's [`stuck_after`](./graph-node-keys.md#stuck_after), else
[`node_defaults.stuck_after`](./hub-settings.md#node_defaultsstuck_after). The remedy is the forge the action calls,
then requeuing. Where the pass bound is too short, raise `action_pass_seconds` before requeuing if the node sets no
`action_timeout_seconds`. Requeuing keeps the chunk's minted graph, so a node's own bound changes only by minting a
graph with a larger one and moving the chunk onto it with `chunk restart --to-graph`
([control-verbs.md](./control-verbs.md#restart)).

`flow-landed` (info): a hub step's turn merged a chunk onto a repository branch. The event's detail names the flow, its
repository and branch, the revision, and the chunks the landing carried. It is written in the same transaction as the
landing's marker, so a merge the hub recorded always has one.

`turn-interrupted` (warning): the hub found a turn on a branch's delivery line with no end and nothing running it — at
boot, after the process running it stopped mid-turn by a crash or a shutdown, or in its own sweep, after a turn's task
ended without ending its turn. It ends that turn `interrupted`, once; a second look finds nothing to end. A turn whose
visit took longer to build than its bound is ended with this event too. A chunk still standing at its step keeps its
place in the line, and one that has left it, such as a stopped chunk, leaves the line in the same write. The event's
detail names the turn, its submission, and that withdrawal. Nothing needs doing: the chunk's next pass reads the forge
before it acts, so it finds any merge the interrupted turn had already made.

`repository-unresolved` (critical): a `deliver` step's chunk commits resolve to no single
[repository](./repositories.md) record — none stands for one of them, or several match it. The step is refused before
any command runs and routes its failure choice; the remedy is creating or editing the repository records, then
requeuing.

`repository-not-linked` (critical): a `deliver` step's chunk commits resolve to a repository record of the tenant that
the chunk's project does not link. The step is refused before any command runs and routes its failure choice; the remedy
is linking the repository to the project ([projects.md](./projects.md#links)), then requeuing.

`forge-capability-missing` (warning): a `deliver` step's repository sits on a forge that lacks an operation the step's
action requires. The hub refuses the visit before the unsupported operation, writes a `hub-log.forge-capability-missing`
artifact, and escalates the chunk once, cause `forge-capability-missing`, naming the capability, the repository, the
forge, and the `credential` the repository acts with. The remedy is the forge, the token, or the action
([forges.md](./forges.md#a-missing-capability)).

`forge-auth-refused` (warning): GitHub refused the credential a call carried with a 401 or 403 that is not a rate
refusal. A `deliver` step records it once when it escalates the chunk `forge-auth`, and the forge-status pass records it
once per work source per pass. The event names the repository and forge, the refusal, and GitHub's sanitized answer: the
operation and route, status, message, documentation URL, and request id, and the credential, binding, and token variant
the call carried. Its refusal is `credential-invalid`, `permission-missing`, `sso-required`, or `token-unsupported`, a
call the token's variant cannot make, such as a fine-grained token's check read on a private repository. It never
carries the token. The remedy is in the escalation's detail and the work item's `error`, not the event.

`credential-check` (info): a credential was checked read-only
([credentials.md](./credentials.md#checking-a-credential)). Recorded once per check, naming no chunk. Its detail carries
the `credential_id` and `counts`, how many operations, the mint among them, ended in each of `proven`, `granted`,
`unproven`, `refused` and `unsupported`; its message says the same, and how many uses the check did not reach. Nothing
the check found is kept anywhere else.

`forge-budget-low` (warning): a forge's [rate budget](./forges.md#the-rate-budget) fell low enough to turn a caller away
before its request was sent. `forge-rate-limited` (warning): the forge refused a call for its rate, so every caller of
that forge and token authority waits until the refusal lifts. Each is recorded at most once per budget per reset window,
naming the forge, the `authority`, the secret, the bucket, the last remaining and limit, and the reset; it names no
chunk. Nothing needs doing unless it recurs: the callers wait and resume on their own. A notice lost to a restart is not
recorded.

`owner-unresolvable` (critical): a runner reached an existing session whose recorded harness owner it cannot resolve
right now. The runner binds every enabled declared harness; it may also bind a disabled harness only for recovery of an
active session ([worker-spawn.md](./worker-spawn.md#harness-identity) owns that distinction). **Unknown** means the
session's harness id is not bound on this runner. Enable it on the runner holding the chunk or run a version that
supports it; never substitute another harness. **Unavailable** means a bound harness is missing the specific capability
being asked of it. The chunk escalates in place with no takeover command, since no other runner can dispatch to that
exact session either — but once the recorded harness is resolvable again on that runner, the operator can take the
session over by hand ([chunk-operations/takeover.md](./chunk-operations/takeover.md)) alongside that remedy; either way,
clearing the escalation still takes one of the supersessions below.

`no-acceptable-harness` (critical): distinct from `owner-unresolvable` above in reaching only a fresh mint, with no
existing session to name — a retry or an interrupted-claim recovery whose prior owner is no longer a member of the set,
or every member of the node's acceptable harness set ([worker-spawn.md](./worker-spawn.md) owns that set and its
resolution) is unknown, unavailable, **unhealthy**, or resolves none of the session's model preference. **Unhealthy** is
distinct from unavailable: a bound harness with every capability wired can still fail its own computed health — a
missing binary, an incompatible or unknown observed version, failed authentication, a `config_conflict` (an ambient
setting that defeats the runner's own wiring, or, on OpenCode, a failed check of the operator's service or store, each
named in the runner's log — [worker-spawn.md](./worker-spawn.md#opencode-configuration) lists them), an unmapped
configured tier, or a recorded selftest failure, all visible with their cause in this runner's own
`GET
/runners/{runner_id}/api/harness-health` diagnostics. The escalation's cause is `no-acceptable-harness`, and its
detail names each attempted harness and why it was skipped; `winter runner status` prints each harness's id,
availability, and health cause beneath such an escalation. The chunk escalates in place rather than minting under the
runner's default harness; with no session ever spawned, the escalation carries no takeover command either.

`harness-version-changed` (critical): an OpenCode 2 launch was refused because the operator's service changed version
since the runner advertised it, and the one relaunch on the version just observed was refused as well — the runner holds
one major version until it restarts ([worker-spawn.md](./worker-spawn.md#opencode-configuration)). The chunk escalates
in place, spending no retry, with cause `harness-version-changed` and a detail naming the refused version and the
remedy: restart the runner on a supported release, then requeue. A fresh spawn has no session, so its escalation carries
no takeover command; a refused resume or judgement carries its session's takeover as any other escalation does.

Escalations appear in the same feed as a needs-human event kind — one row, one surface; a row leaves when its escalation
is superseded by any of a requeue, an operator `chunk restart`, the next attempt's lease, or the chunk ending `stopped`
or `done`.

## Worker stdout and stderr

Every worker invocation's raw stdout and stderr are captured to the runner's own runtime directory, under
`worker-stdout/<lease_id>.<generation>.{stdout,stderr}` — one pair of files per spawn or resume attempt. `stdout`
carries the harness result envelope (cost, usage, `subtype`, `is_error`, the final result text); `stderr` is what the
process wrote before a crash, and is what a `worker-lost` event's stderr tail is drawn from. An operator with a lease id
and generation number (both visible on the chunk's own attempt history) can open the file directly — the layout needs no
lookup elsewhere.

These files outlive the lease: releasing an environment does not delete them, so an invocation's envelope stays readable
well after the chunk that spawned it has moved on — the one place to see exactly what a harness returned after something
has gone wrong (a usage-limit hit, an interrupted worker, a premature exit). They are not durable forever, though — a
periodic sweep prunes both streams once they age past `[worker_stdout] retention_days` in `winter-host.toml` (default 14
days); a file inside the window is left alone regardless of its lease's own state.

## Worker scratch directory

Every worker run gets a private staging directory exported as `WR_TMPDIR`. New allocations live under
`<scratch root>/r-<tail>/l-<tail>/`, normally using the lowercase final four characters of the runner and run IDs.
Collisions extend the newcomer's tail; the full IDs, not the directory names, identify the owners. An allocation stays
at the same path across spawn, resume, judge, and restart while the run remains open.

The scratch root defaults to `<host directory>/tmp`. To choose another root, set it in `winter-host.toml`:

```toml
[worker_scratch]
root = "/short/scratch"
```

A relative root resolves against the host directory; an absolute root is used as an absolute path. Shell variables and
`~` are not expanded. The value must be a non-empty string without NUL characters, and the root must be accessible to
the host. Short paths help programs such as Postgres that have Unix socket path-length limits; an arbitrarily long root
or an extended collision suffix can still exceed those limits.

Unlike `worker-stdout/`, scratch does not outlive its run: the runner removes it after the run closes. Startup
reconciliation preserves active allocations and cleans owned closed allocations left by a crash, without deleting
unknown or another runner's data. Cleanup gives the owner access to unreadable directories inside a closed run's
scratch, without following symlinks; scratch that still cannot be deleted is logged as a warning naming its path and
retried at the next start, which it does not block. Active allocations from the older
`worker-tmp/<runner_id>/<lease_id>/` and `worker-tmp/<lease_id>/` layouts are reused until their runs close; legacy
entries are cleaned only with evidence of ownership and closure.

Before changing the effective scratch root, drain all active worker runs on the host. Pause each runner at the hub to
stop new claims while in-flight chunks finish ([runner-doors.md](./runner-doors.md#the-two-brakes)); a paused chunk or
parked session can still hold an open run. The host refuses a root change while any runs remain active; restore the
previous setting and finish draining before trying again. After draining, the host reconciles the previous root before
switching, and refuses to switch while scratch there cannot be deleted.

## Reading the feed

`GET /api/events` returns the log newest first, filterable by severity, runner_id, chunk_id, kind, since (inclusive),
and until (exclusive), one page at a time: the default page is the newest 200 rows, `limit` reaches 1000, and
`next_cursor` — `null` exactly on the last page — is the `cursor` of the next, older page, so following it reads every
row once, open escalations interleaved. `kind` is an exact match and an unknown kind is an empty page;
`kind=needs-human` reads only the open escalations. The board's Events tab renders the feed live over the SSE spine
(`/api/events/stream`), each row linking to its chunk. A chunk's page links to its own events, and `/events?chunk=<id>`
deep-links the Events tab filtered to that chunk server-side. `winter hub events` reads the same feed from the command
line, with `--severity`, `--runner`, `--chunk`, `--kind`, `--since`, `--until`, and `--limit` mapping onto the route's
filters. One call reads one page and prints its next cursor for `--cursor`; `--all` follows the cursor through every
page instead and is refused beside `--cursor` or `--limit`. `--json` prints the raw rows, `detail` included. A chunk's
timeline interleaves its bounces, with their cause, and its restarts, with who restarted it and from where to where,
among its transitions and migrations in time order.

`GET /api/activity` is a second read the Activity feed at the foot of the board's right rail backfills from on page
load, merging durable chunk occurrences (including distinct claims and node transitions), questions and decisions,
event-log rows, and runner pause/resume facts — newest-first, bounded by `since` (default 24 hours back) and `limit`
(default 200, refused past 200), gated like `GET /api/events`. Activity orders by pure recency, the event log being the
triage view. The rail continues live over the same stream: only chunk frames with causes represented in the durable
activity read enter the feed. Lease and usage telemetry still refresh chunk and spend views but do not repeat a
transition row. Frames sharing a fact-identity key occupy one row across event types, replay, and backfill; a claim
reads as “claimed” rather than as the chunk's previous transition.

## List pagination

Every bulk list the hub serves — `GET /api/chunks`, `/api/queue`, `/api/backlog`, `/api/findings`, and
`/api/garden-proposals` — shares one keyset-pagination contract, the same shape `GET /api/analytics/events` already
used: an optional `cursor` and a `limit` (`ge=1, le=1000`, default 200 — an over-ceiling or zero `limit` is refused with
a `422`, never silently clamped). The response is an envelope carrying the page's rows alongside `next_cursor`, which is
`null` exactly on the last page; a caller wanting every row follows it to exhaustion. An undecodable `cursor` is a `422`
naming `"malformed cursor"`. `GET /api/events` takes the same contract. `GET /api/activity` instead caps `limit` at 200
(also its default) and predates the cursor/`next_cursor` half of it — a bounded, recency-ordered window, not a walk over
the full backing set.

`GET /api/chunks?board_window=true` is the board's own read: it keeps `done` chunks finished within 48 hours **or**
among the 10 most recently finished `done` chunks across the requested scope. The scope is the tenant, or the selected
project under `?project=`; the floor is not applied separately to each project on the tenant-wide read. It also keeps
`stopped` and non-terminal chunks of any age. A windowed page can come back short of `limit`; `next_cursor` is still
`null` exactly on the last page. Without the param the list is unfiltered. An omitted chunk still answers by id at
`GET /api/chunks/{chunk_id}`. `GET /api/chunk-counts` serves the all-time count per derived status, plus a `total`, over
exactly the chunks the unfiltered list pages over — the counts ignore the window.

Each chunk page carries `board_done_policy`: an object for a windowed read, or `null` for an unfiltered read. An absent
field on a response from an older hub means the policy is unknown, not unfiltered. The object names `window_seconds`
(duration in seconds), `floor` (number of newest done chunks), and `done_since` (the UTC cutoff instant). Pages are LIVE
reads, not a snapshot: each page's object describes the policy and cutoff used for that page, so cutoffs can differ
across a cursor walk. Clients must retain that per-page provenance rather than attribute one page's cutoff to all rows.

The board's Tracks layout reads three more routes, each refused to a runner's credentials. `GET /api/env-timeline`
answers every node step a chunk spent in a runner environment within `[since, until)`, grouped host → workspace →
environment: `since` is required, `until` defaults to now, and a window wider than 14 days is narrowed to the 14 before
`until`. A step is sent whole whenever it touches the window. With `latest=true` it answers each environment's newest
step since `since` instead — what it holds now, or what it last held — and ignores `until`; it still looks back no more
than 14 days. Under `?project=` only that project's chunks are laid on the environments. `GET /api/env-timeline/step`
answers one step of `chunk_id` in depth: the one run by the session whose id is `lease_id`, else the one beginning at
`started_at`, else the chunk's newest. It answers a `404` problem when the chunk is unknown (`chunk-not-found`) or has
no such step (`node-step-not-found`). Both reads need `fleet:view`. `GET /api/env-timeline/step/transcript` answers the
transcript of the session that ran a step, named by the step's `chunk_id`, `node_id` and `epoch` — the step read's own
values, the `epoch` telling the step's session apart from the chunk's other sessions at that node: every turn its runner
shipped, with any shipment a later one replaced left out, and `truncated` when some was lost. A session that has shipped
nothing yet answers no turns; an unknown chunk answers a `404` `chunk-not-found` problem. It needs `transcript:read`,
like the chunk's own transcript reads.

## The hub's sweeps

The hub keeps its derived state current with seven sweeps. Each makes one pass over every tenant on its own timer. A
pass that finds a tenant unchanged since it last converged skips that tenant.

| Sweep              | What a pass does                                                                 | Cadence                                                                                                |
| ------------------ | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `forge_status`     | Projects chunk status onto forge labels ([work-sources.md](./work-sources.md))   | `annotation_interval_seconds`, default 120                                                             |
| `event_derivation` | Derives transcript events from new or changed segments                           | [`sweeps.event_derivation.interval_seconds`](./hub-settings.md#sweepsevent_derivationinterval_seconds) |
| `close_drain`      | Closes the work items of delivered chunks ([work-sources.md](./work-sources.md)) | [`sweeps.close_drain.interval_seconds`](./hub-settings.md#sweepsclose_draininterval_seconds)           |
| `tenant_teardown`  | Drains each tenant deletion underway ([tenants.md](./tenants.md))                | [`sweeps.tenant_teardown.interval_seconds`](./hub-settings.md#sweepstenant_teardowninterval_seconds)   |
| `trace_export`     | Exports settled fleet traces, when tracing is on ([tracing.md](./tracing.md))    | `[tracing] sweep_seconds`                                                                              |
| `egress`           | Writes the fact export, when a directory is set ([egress.md](./egress.md))       | `[egress] sweep_seconds`                                                                               |
| `cadence`          | Mints each due errand's run ([cadences.md](./cadences.md))                       | [`sweeps.cadence.interval_seconds`](./hub-settings.md#sweepscadenceinterval_seconds)                   |

Each sweep logs under its own logger, and two names differ from the table: `event_derivation` logs as
`winter_fleet.hub.transcript_events` and `close_drain` as `winter_fleet.hub.work_closure`. The last segment of the
logger name names each pass's `sweep <name>` span.

### Modes

A `[sweeps.<name>]` table in `winter-hub.toml` sets a sweep's `mode`:

```toml
[sweeps.close_drain]
mode = "stepped"
```

`timed`, the default, runs a pass at boot and then on the sweep's timer. `stepped` starts no timer and runs no boot
pass: the sweep passes only when a route below asks it to. Any other value refuses boot with an error naming the key. A
mode set for a sweep this hub does not build, such as `trace_export` with tracing off, changes nothing. These are boot
settings: edit the file and restart to change them.

### Running a pass on request

Two routes run one pass and answer once it has finished, so every write the pass makes is readable when the answer
arrives. Both serve a sweep in either mode, and both refuse a runner's credential.

| Route                                  | Runs                                                                                                 | Who may call        |
| -------------------------------------- | ---------------------------------------------------------------------------------------------------- | ------------------- |
| `POST /api/sweeps/{name}/passes`       | One pass of `forge_status`, `event_derivation`, `close_drain` or `cadence` over the request's tenant | A tenant `admin`    |
| `POST /api/admin/sweeps/{name}/passes` | One pass of any built sweep over every tenant, exactly as a timed pass                               | A hub administrator |

A pass for one tenant reads only its own tenant's corpus and acts in that tenant alone; the change probe stays hub-wide.
It skips a tenant that is not due, just as a timed pass does, and still answers `completed`.

| Answer | Meaning                                                                                                                |
| ------ | ---------------------------------------------------------------------------------------------------------------------- |
| `200`  | `{started_at, finished_at, outcome, error}`; `outcome` is `completed`, or `failed` with the fault's message in `error` |
| `404`  | No sweep this hub builds goes by `{name}`                                                                              |
| `409`  | `{"code": "sweep_in_progress"}`, answered at once: another pass of the sweep holds the lock this one needs             |
| `422`  | The per-tenant route was asked for `tenant_teardown`, `trace_export` or `egress`, which run over every tenant only     |

A pass for one tenant answers `failed` when its tenant's work raised. A pass over every tenant answers `failed` only
when the pass itself raised, which the log records as `sweep failed`; a fault in one tenant is logged against that
tenant, as on a timed pass.

A pass over every tenant holds its sweep's lock. A pass for one tenant holds its sweep's lock in that tenant alone, so
passes for two tenants run side by side. A timed pass that finds its lock held skips that interval and logs
`sweep pass skipped` with `reason="in progress"`. The locks live in the hub's memory and end with the process.

### Stopping a misbehaving sweep

1. Set the sweep `stepped` in `winter-hub.toml` and restart the hub. Its timer no longer starts, and the log shows no
   `sweep pass completed` under its logger.
2. Walk it a pass at a time with `POST /api/admin/sweeps/{name}/passes`, reading the log lines each pass writes between
   calls.
3. Remove the `[sweeps.<name>]` table, or set it `timed`, and restart the hub to put the sweep back on its timer.

## Checking the stores' invariants

Two routes run the invariant checker against a live store and answer with every breach it finds. Each reads its store
inside one read transaction, so every check sees the store as of one moment.

| Route                       | Checks                                                                                                   | Who may call                                     |
| --------------------------- | -------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| `GET /api/admin/invariants` | The hub store across every tenant; a breach within one tenant names that tenant in its `detail`          | A hub administrator; a runner's credential never |
| `GET /api/host/invariants`  | The runner store across every runner on the host, including whether each active lease's process is alive | The host's human lane, as `POST /api/host/ticks` |

| Answer | Meaning                                                                                                                |
| ------ | ---------------------------------------------------------------------------------------------------------------------- |
| `200`  | `{violations: [{invariant, detail}]}`: each breach's check and what it found; an empty list when every invariant holds |
| `403`  | The caller may not run the check: on the hub, anyone who is not a hub administrator, a tenant's own admins included    |
| `409`  | `{"code": "invariants_in_progress"}`, answered at once: another check is running on the same daemon                    |

`invariant` is an open vocabulary: show a value you do not recognise as it is. A daemon runs one check at a time, so
repeated requests cannot stack scans of a live store.

A runner host marks its crash-orphaned leases for resume when it starts, and its next pass reaps them. Until that pass
completes, the live-process check can report a lease whose process died with the host. After a restart, ask the host
only once its first pass has completed: run `POST /api/host/ticks` and wait for its answer.

## Demo mode

`?demo=true` on any board URL hands the board to an automatic tour for an unattended screen; nothing in the UI announces
or links to it — the query string is the whole switch. Demo mode drives real reads, needing a signed-in, permissioned
session like any board ([human-auth.md](./human-auth.md)); it never activates an operator control, so a touring board
cannot pause a runner or answer an ask.

The tour cycles: a random live chunk opens, its detail dock scrolls slowly to the bottom, its Artifacts tab shows random
artifacts each scrolled across its dwell, then the chunk swaps; a chunk with no artifacts ends its cycle early. Four URL
params tune it — `demo_swap_chunk_interval` (2m, one whole cycle), `demo_board_scroll` (60s, the dock scroll, clamped to
half the swap interval so the artifact tour keeps a share), `demo_artifact_interval` (20s per artifact), and
`demo_reload_after` (1h; 0 disables); each takes bare seconds or an s/m/h suffix, an unreadable value falling back to
its default.

A redeploy is picked up: the tour re-reads `index.html` past the HTTP cache at each swap and reloads on a changed
document, `demo_reload_after` the backstop; both reloads happen between chunks, and the params ride the URL so the tour
comes back. The screen is held awake via the Screen Wake Lock API, re-acquired when the tab becomes visible again; the
lock needs a secure context, so a plain-HTTP hub falls back to the display's own idle timer — the usual reason a kiosk
still blanks.

The shape a chunk's steps take as traces — spans, attributes, ids and what never leaves — is in
[tracing.md](./tracing.md).
