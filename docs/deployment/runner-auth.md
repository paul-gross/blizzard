# Runner authentication

Runner authentication is machine identity, a runner authenticating itself to the hub — distinct from human login
([human-auth.md](./human-auth.md)).

Every outbound runner-to-hub call — the reconciliation loop and the work-items proxy alike — attaches
`Authorization: Bearer` with the token the hub issued when it added the runner, and the hub takes the runner's identity
from that token alone. A fleet call with no token, or with one the hub never issued, is refused with a `401` under every
configuration: no runner joins without being added.

A worker's lease token, which it presents to its runner's own API under `/runners/{runner_id}/` on the host, also
authorizes its `POST /runners/{runner_id}/v1/traces` span export, and under `harness_telemetry` its `/v1/metrics` and
`/v1/logs` exports under the same prefix; [tracing.md](./tracing.md#worker-spans) owns what the runner keeps from them.

A runner reading back its own shipped transcript segments (`GET /api/fleet/chunks/{chunk_id}/transcript-segments`) is
further held by that route's own ownership check, which refuses another runner's token. The chunk-scoped garden
findings/proposals and the six analytics counts/spend reads (`GET /api/fleet/chunks/{chunk_id}/garden/...`,
`.../analytics/...`) are not: each is confined only to the chunk carrying a routine run's context, never to the calling
runner's own identity, so any runner the hub added may read them.

`route_token_mode`, scaffolded into `winter-hub.toml` by `hub init` and defaulting to `warn`, requires the
per-acquisition route capability token on every chunk-scoped write. Under `warn` a missing, invalid, or mismatched route
token is logged and the write proceeds; under `enforce` the write is rejected as a semantic failure. Flip it to
`enforce` only after outbound buffers carrying pre-upgrade token-less facts have drained — `warn` already covers that
window, so there is no separate grace period. A `winter-hub.toml` that still sets the retired `runner_auth_mode` boots
with the key ignored.

Shell work has a stricter rule even under `warn`: the hub requires the current holder's valid token to return a check
plan or accept a new shell completion. Replaying an already accepted completion returns its recorded answer without
authorizing another run.

## Adding a runner

`winter hub runner add <name>` mints the runner's id — `rn_` followed by a ULID, which never changes — and its bearer
token together, and records the runner under that name as never connected. It prints both once, the token on a line of
its own beside the `winter runner token set --runner <name>` command that seals it in the host's store, read on stdin
([The host's token store](#the-hosts-token-store)); there is no read-back. The runner's first registration with that
token resolves it to the id, and from then on the `name` its `[[runner]]` in `winter-host.toml` declares replaces the
one `add` was given ([remote-runner.md](../remote-runner.md#point-it-at-the-hub) owns naming).

A fresh `winter-fleet runner init` scaffolds the runner as `runner-local` and, holding no token for it, adds it at the
hub and seals the token the hub issues in the host's store. To keep a runner added by hand instead, scaffold the
directory first — `init` against a hub that does not answer writes the host file and a migrated store and adds nothing —
then set the file's `hub_url` to the hub and the runner's id as the `id` of its `[[runner]]`, seal its token with
`winter-fleet runner token set --runner runner-local`, and run init against the hub: it finds the sealed token and keeps
that runner. To give the runner another name afterwards, change `name`: a sealed token is keyed by the runner's id, so
it follows the rename ([remote-runner.md](../remote-runner.md#point-it-at-the-hub)).

`add` adds the runner in the tenant the call acts in — `--tenant <tenant_id>`, needed only when you belong to several
([tenants.md](./tenants.md#naming-the-tenant-a-call-acts-in)). The runner belongs to that tenant for as long as it
exists: its token names the tenant on every fleet call, and a runner never moves between tenants.

`add` takes a repeatable `--project <id|slug>`, the projects the runner serves; a project the tenant does not hold
refuses the add. Without it, the runner serves the tenant's project when the tenant holds one, and nothing when it holds
several. `winter-fleet runner init` writes the runner's `projects` into a fresh host file as a binding of `default`, or
of each project its own repeated `--project` names, and adds the runner serving them
([projects.md](./projects.md#runners-serve-projects)).

`winter-fleet runner init <dir>` registers the host at the hub its config names — `--hub <url>` or else `WH_URL` sets it
on a fresh config — then joins each `[[runner]]` under it, sealing each runner token the hub issues in the host's store
as it is issued.

It looks for the host's token first, as the host resolves it: `WR_HOST_TOKEN` in the process environment, the host
file's `host_token`, then `WR_HOST_TOKEN` in the directory's `.env`. A held host token is checked with
`GET /api/fleet/host`, and the host it names is kept. Holding none, init adds a host named after the first `[[runner]]`
(`POST /api/hosts`) and writes its token to `.env` as `WR_HOST_TOKEN`; a name a live host of the tenant holds stops
init, naming the conflict. On a hub with `auth.mode = "none"` that needs no sign-in; on one that requires it, the add
runs under your `winter hub login` session for that hub, and with no session init stops and says so. It adds the host in
the tenant `--tenant <tenant_id>` names, by id, never by name; without the flag, in the only tenant you may enter, and
when you may enter several it stops, listing them, ids beside names. A new host adopts each runner whose held token the
hub knows. A held host token whose host serves another tenant than `--tenant` names stops: a host never moves between
tenants. A hub that answers the host routes `404` predates hosts, and init stops.

Every runner init adds is added under the host's own credential (`POST /api/fleet/host/runners`), in the host's tenant,
with no sign-in. With a runner token, init first asks the hub whose it is (`GET /api/fleet/identity`, under the runner's
own token and with no side effects) and acts on the answer:

| The hub answers                                             | `init`                                                                                                                                         |
| ----------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| the token's runner                                          | keeps the token and adds nothing, when the hub holds the runner under this host; otherwise stops, naming `hub runner-host adopt`               |
| the token's runner, in another tenant than `--tenant` names | stops and adds nothing, naming both tenants: drop `--tenant` to keep that runner, or set up a new runner in that tenant from a fresh directory |
| an unknown token                                            | stops, adds nothing, and leaves `.env` untouched, naming the hub it asked                                                                      |
| a revoked token                                             | stops, naming `hub runner enroll <id>` — rotation keeps the runner's id, and an add would not                                                  |
| a retired runner                                            | stops, naming `hub runner reinstate <id>` then `enroll <id>` — retiring revoked the token, and an add would undo the retirement                |
| nothing, or an error                                        | fails and adds nothing, so an unreachable hub never gains a duplicate runner                                                                   |

Both stops on a revoked token or a retired runner say where the new token goes: the host's store, set with
`winter-fleet runner token set`.

An unknown token means one of two things, and only you can tell which. The hub's data was deliberately reset — a
development hub started over — and the runner's id went with it: re-run init with `--allow-readd`, and it adds a fresh
runner and replaces the token. Or the config names the wrong hub, one that never added this runner: re-adding there
would mint a runner at that hub and overwrite the only token the runner holds for its own, so fix `hub_url` instead.
Init never re-adds without the flag.

A host token the hub does not know reads the same way. With `--allow-readd`, init sets the host's store aside, adds the
host afresh, and adds every `[[runner]]` again under it. A host token the process environment or the host file supplies
is never replaced: an unknown one stops init even with `--allow-readd`, since a replacement in `.env` would go unread. A
host token the hub refuses as a retired host's stops init too.

Before it re-adds, init sets the store aside under a timestamped name beside it and migrates a fresh one, so the new
runner never inherits the old one's leases and buffered facts. Nothing is deleted: the old store keeps them. It refuses
while the runner's daemon is running. The store is the host's, shared by every runner it configures, so a runner is
never re-added in place beside another: setting the store aside would drop that runner's backlog. Init refuses, naming
`winter-fleet runner retire` and `winter-fleet runner add`, which replace the one runner and leave the store as it is; a
host re-added sets the store aside once and adds every runner again over it. A runner holding no token whose store still
belongs to a runner stops the same way an unknown token does: put that runner's token back, or re-run init with
`--allow-readd`.

A kept runner whose store names a runner that is neither it, another `[[runner]]` of the host, nor a runner the store
hosts stops before init writes anything. When the store also names one of the host's runners, it is the wrong file: stop
and restore the right store, since a reset would drop the history of the runner it holds. When it names only other
runners, restore that runner's token, or reset the store with `winter-fleet runner store reset <dir>`, which drops every
fact below the hub's high-water mark, so only for a runner with no history.

Init reads the token a runner holds from the host's store alone, keyed by the runner's id; a stored token that does not
open under the host's key stops init, naming `winter-fleet runner token set`, and never reads as no token. Init readies
the host's key before it reaches the hub, minting one when the host holds none, so a key that cannot seal stops init
before anything is added. It seals an added runner's token in the store with the runner's identity row, before it writes
the runner's id to the host file, so a re-run finds that token and keeps the runner.

Init writes only the host's token to `.env`. It replaces only that line, keeps every other line in systemd
`EnvironmentFile` syntax, writes the file owner-only (`0600`) through an atomic rename, and so replaces a symlinked
`.env` with a regular file. When init keeps a host token that a hand-written `.env` holds, it makes that file owner-only
too, leaving its bytes as they are, or warns when it cannot. A host file that holds `host_token` and is readable by
anyone but its owner draws a start-up warning.

If the hub adds the host but its token cannot be written, init exits naming
`winter hub runner-host retire <id> --hub-url <hub>`. An init interrupted after the hub adds a runner and before its
token is sealed leaves that runner at the hub as never connected, under a token nobody has, and `hub runner list` shows
it so: retire it with `winter hub runner retire <id> --hub-url <hub>`, then re-run init.

## The host's token store

A runner's hub token lives in the host's store, sealed with AES-256-GCM under the host's key and bound to the runner's
id and the row's revision, so a sealed token copied to another runner's row or restored at an older revision does not
open. The host reads it from there at every start and every identity check; it is never logged or printed.

The store is the only place a host reads a runner's token. `winter-fleet runner init` and `winter runner add` seal the
token the hub issues to a runner they add, `winter runner token set` replaces one, and `winter-fleet runner ingest`
carries a moved runner's token across. A runner with no stored token halts, naming `winter-fleet runner token set` and
`winter hub runner enroll`. No variable or file supplies a runner's token: `WR_HUB_TOKEN_<NAME>` in the environment or
`.env` is not read, and a host file that holds `[hub_tokens]` is refused at load, naming
`winter-fleet runner token set`.

`winter runner token set [--runner <name|id>] [<dir>|--dir <dir>]` replaces a runner's token. It reads the value from
stdin only, strips a trailing newline, refuses an empty one, and never prints it:

```bash
printf '%s' "$TOKEN" | winter runner token set --runner r-claude --dir /srv/blizzard-host
```

`--runner` may be omitted on a host of one runner. On a running host the verb goes over `host.sock` to
`PUT /api/host/runners/{runner_id}/token` ([runner-doors.md](./runner-doors.md)), and the runner takes the token up at
its next identity check, whether it was refusing or not, with no restart. The route refuses a runner whose hub refused
its token as retired: reinstate and enroll it first. On a stopped host run it as `winter-fleet runner token set`, which
seals the token in the store under the store write guard, and it takes effect at the next start. A runner the host has
halted for want of a token may have its token set either way, for its next start. The verb prints the runner and when
the token takes effect.

### The host's key

The key has two sources; the first that applies wins:

1. **`WR_HOST_SECRET_KEY`**, 32 random bytes in base64, is the only generation when set. `WR_HOST_SECRET_KEY_PREVIOUS`
   optionally names the generation it replaced, so tokens sealed under it stay readable until they are set again. A
   malformed value, or `_PREVIOUS` without the current key, fails the host's start naming the variable, never its
   content.
2. **`data/secret-keys/`** in the host directory otherwise: `0700`, each key file `0600`. The first verb that seals
   mints it — a host start, an offline `tick`, `runner token set` or `runner add` on a stopped host, or an `ingest` into
   the host. `host --check` and reading an ingest's source never mint one.

Run `runner token set` and `runner add` on a stopped host, and `ingest`, with the environment the host's service runs
with: they resolve the key as it does, and `token set` prints where it sealed. Each refuses to seal under a
`WR_HOST_SECRET_KEY` while the host's stored tokens are sealed under its `data/secret-keys/` instead.

Back the key up with the store ([backup.md](../backup.md#the-runner-host)): a sealed token is useless without it. A host
whose key no longer opens a runner's token — the directory lost, or `WR_HOST_SECRET_KEY` swapped — still starts. Each
such runner warns, naming the key generation its token was sealed under, refuses at its first identity check with the
`winter-fleet runner token set` remedy, and never registers under no token. Restore the key, or set each runner's token
again: `winter hub runner enroll <id>` prints a fresh one.

There is no rotation verb. To rotate a key, set the new key as `WR_HOST_SECRET_KEY` and the old one as
`WR_HOST_SECRET_KEY_PREVIOUS`, set each runner's token again with `winter runner token set`, then drop `_PREVIOUS`.

## Rotation

`winter hub runner enroll <id>` rotates an added runner's token: it mints a new one, prints it once the same way, and
records the token it replaces as revoked, the one `add` minted included. Give the new token to the runner's host with
`winter runner token set`; a running host takes it up at the runner's next identity check. It 404s on an id the hub
never added. It answers `409` when the runner was retired or reinstated while the enroll was deciding, and mints and
revokes nothing.

## Revocation

A revoked token is refused with a `401` on every fleet route. The hub records each hash it revokes and never clears it,
so a token revoked once stays dead even after the runner is enrolled afresh.

`winter hub runner revoke-token <id>` revokes the current token and leaves the runner added; it refuses with a `409`
when the runner holds no token, and when the runner was retired or reinstated while the revocation was deciding. The
runner is refused until `enroll` mints a new one.

`winter hub runner retire` revokes the runner's token as part of retiring it
([control-verbs.md](./control-verbs.md#runner-level-brakes)). `enroll` on a retired runner refuses with a `409` naming
`reinstate`; after `reinstate`, `enroll` mints a fresh token.

`add` and `enroll` require the `runner:add` permission, and `revoke-token`, `retire`, and `reinstate` the
`runner:retire` permission; a tenant's `admin` holds both, in that tenant.

## Hosts

A host is the machine a set of runners lives on, recorded in the tenant that added it. It has its own id — `hs_`
followed by a ULID — a name, and its own bearer token, separate from every runner's. `winter hub runner-host add <name>`
mints the id and token together and prints both once, the token as a `WR_HOST_TOKEN=<token>` line; there is no
read-back. A host reads its token as `WR_HOST_TOKEN`, from the process environment, the host file's `host_token` key, or
the host directory's `.env`, so the printed line goes into the host directory's `.env` as it is. The group is
`runner-host` because `winter-fleet hub host` launches the host daemon. Host names are unique among a tenant's live
hosts, and a taken name refuses the add.

The host token reaches only the host's own routes, under `/api/fleet/host`: reporting the machine's workspace, reading
its record back, adding a runner under the host, retiring one of its runners, and pushing the host's own facts (its
subscription usage samples and misses) to `/api/fleet/host/events`, de-duplicated against a mark of the host's own. It
is refused on every runner route, and a runner's token is refused on the host routes. A host acts only on runners it
holds; another tenant's runner is refused as unknown.

One route takes either credential: `POST /api/fleet/sign-ins/confirm`, which answers whether a person may still be
signed in to that runner or host and, if so, with their username, role and verbs in its tenant
([human-auth.md](./human-auth.md#who-may-sign-in-to-a-runner)). A leaked runner or host token therefore also tells its
holder that much about any user id it names in the tenant.

`add --adopt <runner_id>` (repeatable) adds the host and takes the named runners under it in one transaction, so there
is no moment the host exists without them. `winter hub runner-host adopt <host_id> <runner_id>` takes an existing runner
under a host later; `release` takes it out again. A runner is held by at most one host, and
`winter hub runner
add --host <host_id>` adds a new runner already under one. `runner-host list` shows the tenant's live
hosts, `--all` adds the retired, and `get <host_id>` prints one with its runners.

Everyone in the tenant sees the same host order. Hosts start in the order added, and new hosts go last. Drag a card on
Fleet or use **Move up** and **Move down**. The order affects display only, not which runner claims work.

In the Rust CLI, run `winter hub runner-host move <host_id> --before <other_host_id>`. Use `--after <other_host_id>`
instead to place it immediately after that host, or `--front` to put it first. Use live host ids from
`runner-host list`. The command prints the moved host in the same format as `get`. `winter hub runner list` follows that
host order, oldest runner first within each host, with unhosted runners last.

A host's report is recorded as it arrives and never refused over its content; a name the report carries that another
live host holds is not recorded. The hub publishes a `host-changed` event only when a report changes what it holds.

A hosted runner's bindings and subscription are checked against its host's latest report. A binding whose workspace the
host has not reported, and a subscription outside the host's roster, are flagged on the runner's views and in the
registration answer, never refused; the hub offers the runner no work through a flagged binding, and none at all under a
flagged subscription. A direct claim is judged the same way against the host's latest report: one through a flagged
binding, under a flagged subscription, or through a workspace other than the one the runner binds the chunk's project to
is refused with `409` and `reason: binding`.

`runner-host revoke-token <host_id>` revokes the host's token and leaves the host recorded; `enroll <host_id>` mints a
new one, printed once as a `WR_HOST_TOKEN=<token>` line, and records the token it replaces as revoked. A revoked hash
stays dead, as for a runner. `runner-host retire <host_id>` revokes the token and retires the host, then retires each
runner under the host when its retirement lands; a runner moved to another host before then is left alone, and one
released and reinstated while the retire works through the others makes it answer `409`, leaving that runner's fresh
token and chunks alone. It refuses while a runner still holds routes unless `--force` is given, and records the
signed-in caller as who retired it. Between the host's retirement and its last runner's, a runner is still held but its
host is gone: `release` of a runner the retire has not retired yet refuses with a `409` naming the host, and running
`runner-host retire` again finishes the retire, after which the runner can be released. `enroll` on a retired host
refuses with a `409`. When another verb changes a host's or runner's lifecycle while `adopt`, `release`, `retire`, or
`add --adopt` is deciding, the verb writes nothing and answers `409`; running it again decides it on the current state.

`add`, `enroll`, `adopt`, and `release` require the `runner:add` permission, `revoke-token` and `retire` the
`runner:retire` permission, and the reads `fleet:view`.

The board's runner panel, the Fleet registry, is a glance: its layout is described in
[board.md](./board.md#fleet-spend), and each runner's name links to the Fleet tab. It carries no host cards and no
actions. The host cards, and the verbs below, live on the desktop Fleet tab. To an identity holding `runner:retire`, a
host's card carries retire and revoke-token, and to one holding `runner:add`, enroll. Retire and revoke-token each ask
for confirmation first. A retire the hub refuses shows the refusal and asks again before forcing it. Enroll shows the
new token once. Releasing a runner back to standing alone is a CLI and API verb (`winter hub runner-host release`,
`POST /api/hosts/{host_id}/releases`), not a button.

On a desktop-width screen the Fleet tab lists the hosts, then the runners under no host, and shows the selected one
beside the list. A host's detail carries the same retire, revoke-token and enroll in its title bar, with the same
confirmations, over its connection facts, subscription usage, runners and workspaces. A link to a runner that runs under
a host, such as one shared from a phone, opens that runner's own view: its subscription usage and its runner row, with
**Pause** or **Resume** in its header to an identity holding `runner:pause`.

On a phone the Fleet tab is the board's runner panel, each runner also carrying a full-width hub pause/resume toggle to
an identity holding `runner:pause`. A host's heading opens its detail behind a back bar: the same connection facts,
subscription usage, runners and workspaces, each held chunk opening its chunk page, but no host verbs. A runner's card
opens the runner itself — its own view under a host, or its detail when it stands alone. Retire, revoke-token and enroll
are desktop-only.

### A registered host

A host that holds a host token is **registered**; one that holds none is unchanged, runs one runner, and that runner
reports itself as it always has. A registered host:

- **Reports itself on every host tick.** It posts every `public_url` origin, in declaration order (the first stays the
  canonical `url`), the panel's sign-in callback URIs, each workspace with the environments it holds, and the
  `[[subscription]]` roster it declares to `POST /api/fleet/host`, and its runners stop sending a roster of their own.
  It reports once before any runner ticks, so a runner the hub has released from the host never claims across a restart
  while the hub answers; a report that fails or times out starts the runners anyway.
- **Records who it is from the hub's first answer.** The host id and tenant land once in the store's `host_identity` row
  and are never edited. A later answer naming another host or tenant is a refusal of the host's token, not an update:
  the runners keep working, the host's facts stay buffered, and the panel shows the refusal.
- **Drains its own fact lane.** Its subscription usage samples and misses ride the host's lane, `host_outbound_buffer`,
  to `POST /api/fleet/host/events`, never a runner's lane, and leave only while the latest report was answered with the
  host's own identity. Against a hub from before hosts, which answers the host routes `404`, the runners keep working
  and the facts wait in the buffer.
- **Runs several runners.** The host file may hold more than one `[[runner]]`, each with its own token; without a host
  token, a second `[[runner]]` is a host error.
- **Halts a runner its hub does not hold.** From each answered report, the host judges every runner: held under the
  host, not held, or standing in another tenant than the host's. A runner not held, or in another tenant, halts alone —
  it drives no lease and delivers nothing, its hub proxy answers `503`, and the others keep working — and resumes within
  a host tick of the hub holding it again. A hub that has not answered, refuses the host's token, or predates hosts
  never halts a runner this way.

### Adding and retiring a host's runners

A host's runners are records in its store: each runner the host serves has a `hosted_runners` row, and an append-only
history of facts says when it was added and when it was retired. The store, not the host file, says which runners are
the host's, and neither verb below writes `.env` or `winter-host.toml`, nor creates a directory for the runner.

`winter runner add <name> --project <p>` adds a runner to a registered host under the host's own token, with no hub
sign-in. It first judges the name, projects and settings as a settings write would, and refuses every failing key before
the hub is asked. A name another of the host's active runners holds is refused the same way. It then checks that the
[host's key](#the-hosts-key) can seal, and refuses before the hub is asked when it cannot. The hub then mints the runner
under the host (`POST /api/fleet/host/runners`), and `add` writes its identity, first settings revision, hosted row,
`added` fact and sealed token in one store transaction. `--project` repeats; `--workspace` names the host's workspace
each project runs in — once for all, or once per `--project` — and defaults to the host's only one; `--agents` likewise,
defaulting to `1`. A `--workspace` the host does not hold as an active workspace record refuses the add before it
reaches the hub.

`winter runner retire --runner <name|id>` retires the runner at the hub under the host's token, with `--force` releasing
the chunks it holds, then records the `retired` fact. Without `--force`, a runner still holding chunks is refused by the
hub, which names them. A runner retired or reinstated at the hub while `retire` is deciding refuses it with a `409`; run
it again ([control-verbs.md](./control-verbs.md#retire-and-reinstate)). The verb prints the chunks the retire released.
Retirement is final: the runner's identity, settings and history stay in the store, a retire of a retired runner asks
and writes nothing, saying it is already retired, and no add or start brings it back.

Which command to run depends on whether the host is running; each says which path it took:

- **On a running host** `winter runner add` and `retire` call its routes over the socket — `POST /api/host/runners` and
  `POST /api/host/runners/{runner_id}/retire` ([runner-doors.md](./runner-doors.md#the-hosts-routes-and-each-runners)).
  The host starts an added runner at its next tick, and drains a retired one at its next tick, while the runners beside
  it keep ticking: the drained runner's routes are withdrawn, its workers drained, and its sealed token deleted.
- **On a stopped host** `winter-fleet runner add` and `retire` write the same transaction to the store directly, under
  the store's write guard. An added runner starts at the host's next start, and the file's runners are hosted first, as
  that start would. `--runner` also takes the id of a runner the store holds retired.

A retired runner's `[[runner]]` is no longer read. A stopped-host retire leaves it in the file and says to remove it;
each start warns of it, naming the runner, until it is removed. Removing a `[[runner]]` from the file no longer retires
its runner: retire it with the verb. `init` records each runner it joins the same way, with a hosted row and an `added`
fact under the `cli` door and the `init` actor. A runner retired at the hub by another path, such as
`winter hub runner retire`, is recorded retired by the host at its next tick and drained the same way.

A runner the hub minted is written to the store in a separate step: a host that crashes between the two leaves a runner
the hub holds as never connected and the host does not hold. It is inert; retire it at the hub with
`winter hub runner retire <id>` and add it again. A start that fails is listed as `start_failed`, naming the step and
the error, and is retried at the next tick. Both verbs refuse a host holding no host token; register it with
`winter-fleet runner init`.

`GET /api/host/registration` reads where the host stands — `unregistered`, `pending` until its first report,
`registered` with its host id and tenant, `refused`, `no_hosts`, or `unreachable` — with the facts waiting on its lane.
The host page of the panel shows it. A served runner its hub halts is listed by `GET /api/host/runners` as `halted`,
naming why, and its own views still read. A runner the store hosts that the host has not started yet is listed as
`starting`, and one whose latest start failed as `start_failed`, with the step and the error.

### The host's workspaces and subscriptions

A workspace reports both its total environment capacity and the maximum environments its provider can give one claim.
The basic provider's per-claim limit is one; winter's is the number of named environments, including zero. A winter
workspace with more than one environment must configure a shared workspace root.

A host's workspaces and subscriptions are records in its store, each seeded once from the host file's `[[workspace]]`
and `[[subscription]]` at the first start that finds no record of that key. From then on a file edit to a seeded one
changes nothing; change it with `winter runner workspace` or `winter runner subscription` — `create`, `list`, `get`,
`edit`, `retire` and `enable`, settings given as `KEY=VALUE` with each value a TOML value — or the host's routes
([runner-doors.md](./runner-doors.md#the-hosts-routes-and-each-runners)). On a running host the verbs go through those
routes and the host takes the write up at its next tick; on a stopped host run `winter-fleet runner workspace` or
`winter-fleet runner subscription`, which write the store under its write guard. Each says which it did.

Every write — create, edit, retire and enable — needs superuser authority and refuses a worker credential. The workspace
prompt routes, `GET`, `PUT` and `DELETE /api/host/workspaces/{workspace_id}/prompt`, do not: any signed-in panel user
may set or clear a workspace's prompt, as before.

Which panel controls a session is offered on the Settings tab is owned by
[the Settings tab](./runner-settings.md#the-settings-tab).

A runner bound to a workspace the host does not serve, or naming a subscription it does not hold, keeps running: it
claims nothing through that binding, and declares no subscription. A runner settings write that names either is refused.

### Ingesting a runner from another store

`winter-fleet runner ingest <source> --runner <name|id> [--workspace-id <id>] [--dir <host dir>]` moves one runner into
this host: its rows, its configuration and its token, re-sealed under this host's key. The source is another host's
directory, an archive store that `winter-fleet runner store reset --runner` wrote, or a runner directory that has not
graduated to a host. Take the runner under this host at the hub first:
`winter hub runner-host release <host_id> <runner_id>` on the host that holds it, then
`winter hub runner-host adopt <host_id> <runner_id>` on this one.

The ingest reads the source only through a copy taken with SQLite's backup API over a read-only connection, migrated to
this build's schema, so the source's store is not written until the runner's rows leave it. Then it:

1. copies the runner's rows into this host's store in one transaction, which records the ingest and seals the runner's
   token under this host's key, never replacing a token this host already stores for it. The source's token is its
   stored one, opened under the source directory's own `data/secret-keys/`, or else under `WR_HOST_SECRET_KEY` for a
   source sharing this host's environment — or, when the source stores none, the source `.env`'s. An archive store's
   token is never read: the runner's token must already be on this host;
2. appends the runner's `[[workspace]]` unless this host declares one with the same root and environments, with a
   relative `prompt_file` made absolute against the source host's directory, its `[[subscription]]` unless this host
   declares that slug, and its `[[runner]]`, with each path key that points into the source rewritten to a copy of that
   file or directory under `ingested/<runner-id>/`, keyed by the runner's hub-minted id;
3. removes the runner's token from the source's `.env`, if it holds one; this host's `.env` is not written;
4. deletes the runner's rows from the source, its stored token with them. A source store left with no runner is moved
   aside whole under a timestamped name.

An archive carries rows only, so the runner's `[[runner]]` and token must already be in this host, as a reset leaves
them; ingest refuses an archive otherwise. The source host keeps the runner's `[[runner]]`, which halts there for want
of its token. A crash between the deletion of the runner's rows from the source and of its stored token can leave that
token behind in the source; the source host still halts the runner, since its hub holds it under this host now.

A runner directory that has not graduated is read as the host of one it would graduate to ([upgrade.md](../upgrade.md)):
its store is `data/runner.db`, its `[[workspace]]` and `[[runner]]` come from `blizzard-runner.toml` by graduation's key
placement, and the runner takes the id its store records. Its token is read from `BZ_HUB_TOKEN`, or the variable the
file's `token_env` names, and that variable is what leaves the source's `.env`. A runner before hosts takes no lock, so
only its `runner.sock` is probed. Its store holds that one runner and stays at the schema it ran, so the last step moves
it aside whole rather than deleting rows from it. A file declaring several `[[subscription]]`s, or a `db_url` naming
another store, is refused: graduate that directory by hand, then ingest the host it becomes.

The ingest refuses, changing nothing, when:

- this host or the source is running: its lock is held, or something answers on its `host.sock` or `runner.sock`;
- this host holds no host token, its hub does not hold the runner under it — the refusal names the `adopt` to run — or
  the runner's identity in the source names another tenant than this host's. A host that has not recorded its identity
  yet records the hub's answer;
- the runner holds an open elicitation or takeover in the source;
- this host already declares a runner of that name or id, or its store holds the runner from no ingest of this source;
- this host gives the runner's workspace id to another root or set of environments. `--workspace-id` names a new id,
  which the copied rows and the workspace's prompt override take. It is refused on a runner bound to more than one
  workspace, and for an id this host gives to another workspace. A source workspace that is one of this host's under
  another id is refused, naming that id for `--workspace-id`;
- a held environment of the runner is one a runner of this host holds;
- the source holds no token for the runner, stored or in its `.env`, or this host holds a different one, stored or in
  its `.env`;
- the source's stored token does not open under the source's key, naming both remedies: set the token on the source
  first with `winter-fleet runner token set`, or supply the source's key;
- both stores hold a different prompt override for one workspace, naming both;
- the source store is at a revision this build does not know, or behind the one that scopes every table by runner, which
  leaves its rows no way to be removed one runner at a time. A source between that revision and this build's head is
  ingested, and the removal deletes only from the tables it has.

Re-running an interrupted ingest completes it: a runner this host's store holds from an ingest of the same source skips
the copy and finishes the configuration and the removal. If the source has run since the copy, its liveness stamp moved,
and the ingest refuses, naming both stores.

## A token that names another runner

At the head of every tick the runner asks the hub which runner its token belongs to (`GET /api/fleet/identity`) and
compares the answer with the runner its host file configures, the `[[runner]] id` the store is bound to. When they
differ — a wrong token, or a `hub_url` pointing at another hub — the runner refuses to drive its leases or deliver its
buffered facts, and checks again on the next tick, so putting things right resumes it with nothing lost. A token the hub
refuses — unknown, revoked, or its runner retired — is a refusal of its own, shown as `REFUSING:` with the hub's reason
and checked again each tick the same way. A hub that cannot be reached leaves the verdict as it stood: an outage never
reads as a mismatch.

The runner logs the refusal once, at warning severity, naming both runner ids and what restores it, and
`winter runner status` shows it. The host's runner listing (`GET /api/host/runners`) and the runner's hub forwards name
the same sentence:

```text
REFUSING: token belongs to runner rn_…, not the configured rn_… — set the token of runner rn_… with `winter-fleet runner token set --runner rn_…`, or correct `[[runner]] id` in <dir>/winter-host.toml
```

A runner whose version the hub's version window refuses is shown as `REFUSING:` with what to upgrade, and one its host's
hub does not hold, or holds in another tenant, as `HALTED:` with why.

Each check first compares the revision of the runner's stored token with the one it holds, and opens the token again
only when it has moved, so setting the token with `winter runner token set` resumes a refusing runner in-process, with
no restart, and a runner that is not refusing presents the new token from its next check
([The host's token store](#the-hosts-token-store)).

When the store, not the token or the `id`, is what is wrong, `winter-fleet runner store reset <dir>` moves the store
aside under a timestamped name and migrates a fresh one in its place. It deletes nothing: the old store keeps its
undelivered facts and in-flight leases beside the new one. It refuses while the host holds the directory or a pre-host
daemon answers on its `runner.sock`, and for a store that is not a SQLite file. Start the host again, and the fresh
store is bound to the configured `[[runner]] id`. A store that names the runner is not reset: a runner with history
keeps its facts at the hub, and the fresh store drops every fact below the hub's high-water mark, so restore the right
store instead. Reset only a store that is foreign to the configured runner and holds nothing to keep.

`winter-fleet runner store reset <dir> --runner <name|id>` resets one runner alone. It writes that runner's rows to an
archive store beside `host.db`, named `host.db.<runner>.<UTC stamp>`, migrated to the current schema and renamed into
place whole, and only then deletes them from the host's store. The runner's outbox counters stay, so a runner that runs
here again never numbers a fact at or below one its hub already holds. A runner the host file no longer declares is
named by its id. The archive is an ingest source
([Ingesting a runner from another store](#ingesting-a-runner-from-another-store)). It refuses as the whole-store reset
does.

`winter runner status` also names the runner's tenant beside its id, as `tenant=<name> (<tenant_id>)`, once a hub that
names it has answered.
