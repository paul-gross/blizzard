# Runner doors

The host daemon serves one API on two listeners — same app, same routes; the door depends on who the client is.

## The host's routes and each runner's

The host serves one origin. What belongs to the host answers at the root:

- `GET /api/health` — the host's version.
- `GET /api/ready` — the store's readiness, beside a `runners` list naming each runner the host holds, its id, name, and
  whether it is `serving` or `halted`.
- `/api/auth/*` — the panel's one sign-in.
- `GET /api/events/stream` — the host's one event stream.
- `/api/host/*` — the host's own reads: `runners` (each runner's brake, bindings, and agents in use, or a halted one's
  reasons, a starting one, or a failed start's step and error), `workspaces`, `environments` (grouped by workspace, each
  held one naming its runner and project), and `subscriptions` (each naming the runners that spend it), each list
  carrying every record's `revision`, `state` and settings, and `?retired=true` listing the retired ones too; and the
  host's workspace and subscription records' verbs — `POST /api/host/workspaces` and `POST /api/host/subscriptions`
  create one from its key and settings, named as the host file's `[[workspace]]` and `[[subscription]]` name them;
  `GET /api/host/workspaces/{workspace_id}` and `GET /api/host/subscriptions/{slug}` read one; `PATCH` on the same path
  edits one under `If-Match: <revision>`, absent keys unchanged and `null` returning a key to its default; and
  `POST …/retire` and `POST …/enable` retire and enable one, a retire of a retired record or an enable of an enabled one
  writing nothing. A create or edit the host file would fail at boot answers `422 settings_invalid`, an existing key
  `409 workspace_exists` or `409 subscription_exists`, an unknown one `404 workspace_unknown` or
  `404 subscription_unknown`, and a stale `If-Match` `409 revision_conflict`. Each write needs superuser authority and
  backs `winter runner workspace` and `winter runner subscription`
  ([runner-auth.md](./runner-auth.md#the-hosts-workspaces-and-subscriptions)); the host takes a write up at its next
  tick, with no restart. And `workspaces/{workspace_id}/prompt` (`GET`, `PUT`, `DELETE`) reads and writes the workspace
  record's prompt, `PUT` setting `prompt` and `DELETE` returning it, `prompt_file` and `prompt_package` to their
  defaults; it answers `404` for a workspace the host does not hold, and takes no `If-Match`; and
  `PUT /api/host/runners/{runner_id}/token`, which seals a runner's hub token in the host's store and answers `204`, or
  `404 runner_unknown` for an id the host does not hold, `409 runner_retired` for a runner whose hub refused its token
  as retired, and `422 token_blank` for a blank value — it needs superuser authority, never echoes the token, and backs
  `winter runner token set` ([runner-auth.md](./runner-auth.md#the-hosts-token-store)); and `POST /api/host/runners`,
  which adds a runner from `{name, projects, settings}` — `settings` names its `agents` — under the host's token and
  answers its view as `starting`, or `422 settings_invalid` with every failing key, `409 host_unregistered` on a host
  holding no host token, `409 host_key_unusable` when the [host's key](./runner-auth.md#the-hosts-key) cannot seal the
  new token, `409 hub_refused` naming the hub's refusal, and `503 hub_unreachable`; and
  `POST /api/host/runners/{runner_id}/retire`, which retires one from `{force}` and answers its view as `retired` with
  `released_chunk_ids` and `already`, true for a runner already retired, of which nothing is written; or
  `404 runner_unknown`, `409 host_unregistered`, `409 hub_refused` and `503 hub_unreachable` — both need superuser
  authority and back `winter runner add` and `retire`
  ([runner-auth.md](./runner-auth.md#adding-and-retiring-a-hosts-runners)); and `POST /api/host/ticks`, which runs one
  pass of the host's own work and answers once it has finished ([Stepping a host](./control-verbs.md#stepping-a-host));
  and `GET /api/host/invariants`, which checks the runner store's invariants across every runner on the host
  ([Checking the stores' invariants](./observability.md#checking-the-stores-invariants)).

Everything that belongs to one runner — its leases, dashboard, asks, control verbs, `ticks` route, takeovers, traces,
worker hooks, and OTLP receiver — answers under `/runners/{runner_id}/`, keyed by the hub-minted id:
`/runners/{runner_id}/api/...` and `/runners/{runner_id}/v1/{traces,metrics,logs}`. An id the host does not hold answers
`404`; a runner it holds halted answers `503` naming its reasons. Nothing answers at the unprefixed paths a lone runner
once served: an API path no route matches answers a JSON `404`, never the panel. `openapi/runner.openapi.json` documents
both halves in one document, with `runner_id` a path parameter on every runner operation.

## The two listeners

The unix socket `host.sock`, mode 0600 in the host directory, is the CLI local verbs' door (`runner pause`, `start`,
`clear-floor`, `takeover`), addressed via `--dir` or `$BZ_RUNNER_DIR` — no port, no config file read. The TCP port (8431
by default) is the door for the host's web panel (same-origin on the page's own host) and for worker hooks such as
heartbeat and ask, which address their runner via the spawn-injected `BLIZZARD_RUNNER_URL`,
`http://<host>:<port>/runners/<runner_id>`. The TCP listener exists because a browser cannot open a unix socket; the
socket exists so operator controls depend on no port, filesystem permissions being their access control.

`--runner-url` (or `$BZ_RUNNER_URL`) points a local verb at the TCP door instead, for a shell that cannot see the
runtime dir or open the socket; both flags explicitly is an error, an explicit flag beats either variable, and both from
the environment means the socket wins as default transport. `$BZ_RUNNER_URL` and the spawn-injected
`BLIZZARD_RUNNER_URL` are different namespaces — operator setting versus per-worker identity — and setting one does not
affect the other.

Run the local verbs as the service account: the socket is 0600 and the unit runs as `blizzard`, so any other account —
root included — fails with EACCES; run `sudo -u blizzard winter runner …` for a running host, with `winter` on the
`PATH` sudo gives that account or named by its full path, from a directory at or below the `.winterrc` that
[selects its version](../install.md#giving-workers-the-runner-client), such as the account's home, and
`sudo -u blizzard <venv>/bin/winter-fleet runner …` for a stopped one.

If a CLI verb reports an `unreadable answer from the runner`, it reached a host but could not read its response. The
diagnostic names the verb and the door it reached, without printing the response. Restart that runner host on the same
build as the CLI, then try again. For a write, check its effect before retrying: the host may have performed it even
though the CLI could not read its answer. This is distinct from a connection error against a stale socket.

`winter runner status --json` prints the same view as one JSON object. When the command fails, it prints one
`{"error": {"message": …}}` object instead and exits with the same code as the text form.

The board's copyable wrapped takeover command supplies only `--dir` — not the service account, the directory or `PATH`
that account needs for `winter`, or the host: `--dir` names a path on the runner's host while the board serves from the
hub, so on a split deployment a pasted command can land on the wrong machine entirely.

## Socket lifecycle and the single-writer store

`systemctl stop` or SIGTERM unlinks the socket on the way out, so a client verb reports no daemon serving; `kill -9`,
OOM, or reboot leaves the socket file behind, so the verb reports a connection error against the corpse. Either way the
next host start is clean: it clears a socket nothing is serving, and refuses to start beside a live host — one holding
the directory's `data/host.lock` — or a pre-host daemon still answering on `runner.sock`, the store being single-writer.

With no daemon running, client verbs report that rather than reading the store behind its back — a client verb reaches
the store only through the daemon that owns it. The writing offline maintenance verbs — `migrate`, `tick`,
`transcript backfill` and `reship` ([transcripts.md](./transcripts.md)) — open the store directly and run with the
daemon stopped, enforced by their own refusal; the read-only `winter-fleet runner prompt status`, `diff`, and `install`
open it for one query and need no refusal, the single-writer constraint binding writers only. `prompt clear` is the one
`prompt` verb that is a client verb: it writes the store, so it goes through the daemon, at
`DELETE /api/host/workspaces/{workspace_id}/prompt` for the workspace the other `prompt` verbs resolve.

## Choosing the runner: `--runner`

`status`, `pause`, `start`, `takeover`, `requeue`, `selftest`, `traces status`, `traces replay`, and `transcript list`
and `get` each act on one of the host's runners, which `--runner` names by name or by id. The verb resolves it against
the running host's `GET /api/host/runners`, over either door, and addresses that runner under its prefix. Omitted on a
host of one runner, it is that runner. On a host of several runners `--runner` is required: omitted, or naming none the
host holds, the verb fails naming the host's runners. A runner the host holds halted by its own configuration fails
naming why; one its hub halts is still served, so `status` reads it and names the halt. `clear-floor` takes `--runner`
the same way, but only in place of `--subscription`: it names exactly one of the two, so omitting both fails.

The offline verbs — `winter-fleet runner` `tick`, `transcript backfill` and `reship`, `harness status`, and the `prompt`
verbs — read the host file rather than the running host, and take `--runner` the same way: optional on a host of one
runner, required on a host of several. The `prompt` verbs use it only to pick the workspace — the runner's own — whose
prompt they read or clear; the override `prompt clear` drops is the host's, per workspace.

## The web panel and its stream

The TCP door also carries `GET /api/events/stream`, a `text/event-stream` route deliberately absent from the OpenAPI
spec (no generated client calls it): it publishes lease, ask, escalation, takeover, environment, and fact changes the
instant they happen, replaying from `Last-Event-ID` on reconnect like the hub's own stream (`?from=latest` instead joins
at the latest event, with no replay) ([observability.md](./observability.md)). Every runner-scoped frame carries its
runner's `runner_id`; an `environment-changed` frame is the host's and carries none. The panel renders leases,
environments, asks, escalations, takeovers, and facts live off that stream; dashboard and leases reads keep a one-minute
poll only as a backstop, and the session read has no poll — a stream 401 routes into the same recovery seam as any
read's 401.

The panel's top-bar Pause/Resume control issues the identical `PATCH /runners/{runner_id}/api/runner` the CLI's local
verbs use — the same write path, not a second one. The panel's Requeue on an escalation and its Run selftest issue the
same `POST /runners/{runner_id}/api/chunks/{chunk_id}/requeues` and `POST /runners/{runner_id}/api/selftests` routes the
CLI's `runner requeue` and `runner selftest` use. The requeue route takes an optional body, `{"note": "<text>"}`, which
the runner carries to the hub for every later session on the chunk; the CLI sends it only with `--note`, and the panel
sends none.

## The two brakes

The local brake means start no processes on this machine — no new claims, no restart-resume, no requeue respawn, no
judging an exited worker (judging resumes a session); the hub brake (`winter hub runner pause`) only stops new claims,
in-flight chunks running on. Neither brake is a drain: a running worker is left alone (bar a restart's fenced-out
worker, which the local brake still kills — [control-verbs.md](./control-verbs.md#restart)), and every lease, route, and
retry budget the local brake defers picks up exactly where it left off once cleared, unless an operator moved the chunk
— `winter runner pause --help` carries the full contract.

`runner pause` and `runner start` are pure clients of the runner's API that never contact the hub, so they keep working
while it is unreachable. Each brake clears only where it was set: `runner start` locally, `winter hub runner resume` at
the hub. Because the panel toggle can only move the local brake, the panel shows a Paused-by-hub badge whenever the hub
brake is set, so an off toggle still explains why the runner is not filling; clearing the hub brake stays hub-only.

One non-operator trigger engages the identical local brake: a configured spend ceiling ([spend.md](./spend.md)) — so a
runner can read `[paused: local]` with no `runner pause` ever issued; clearing is the same explicit `runner start` or
panel Resume, and `hub status` names the ceiling reason.
