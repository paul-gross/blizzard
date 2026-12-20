# Remote runner

This document owns the runner-side pointing at a hub on another machine — the `hub_url`, the runner's identity, and what
network distance changes. It works against any reachable hub: the reference compose deployment
([`docs/install.md`](./install.md)), the colocated systemd install ([`docs/deployment.md`](./deployment.md)), or any hub
you can `curl`.

Nothing dials into the runner — it reaches the hub outbound-only and introduces itself, so a machine behind NAT or with
no inbound firewall rule is fine: no port to open, no address the hub needs to know.

## Install

Install the version [`docs/versioning.md`](./versioning.md#the-hubrunner-skew-window)'s skew window allows against the
hub, from that release's requirements file with the commands in [`docs/deployment/install.md`](./deployment/install.md).
On a runner-only machine, follow [`docs/deployment/install.md`](./deployment/install.md)'s "First install" for the
service account, the release-pinned venv, and the unit — but skip `winter-fleet hub init` (a runner machine hosts no
hub), install only the `blizzard-runner.service` unit, and don't enable it yet. Stop before step 6: its
`winter-fleet runner init` names no hub, so it would try to add the runner at the default `http://127.0.0.1:8421`.
[Add](#add) runs init against the real hub and starts the unit. Workspace and harness bindings are configured exactly as
in the colocated install; distance changes none of that. The machine also needs
[the native Runner client](./install.md#giving-workers-the-runner-client), which its workers run.

## Point it at the hub

Only the config differs from the colocated case — in the runtime dir's `blizzard-host.toml`, a host key and a runner key
do the pointing:

- `hub_url = "https://hub.example.net"` — the hub's front door, not localhost. Give the runner the hub's TLS front door,
  not a bare container port: the runner's bearer token rides every call and deserves transport encryption.
- `name = "anna-laptop"`, under the runner's `[[runner]]` — the label `hub runner list` and the board show beside the
  runner's id. It identifies nothing: two runners may share a name, and every operator verb takes the id. `init` writes
  `runner-local`, and a `[[runner]]` without a name is refused. The runner's `id` beside it is written by `init` from
  the hub's answer; leave it as written.

A third key, the `[[runner]]`'s `projects`, names the projects the runner serves as bindings, each
`{ project = "<id or slug>", workspace = "<workspace id>" }`; `init` writes a binding of `default` and a runner-level
`agents = 1`, the one count every binding shares. The key is required, and a runner without it is halted;
`projects = []` serves none ([deployment/projects.md](./deployment/projects.md#runners-serve-projects)).

The file's `hub_url` is authoritative: `BZ_HUB_URL` seeds it only at `winter-fleet runner init` time, as `--hub <url>`
does over it, and a running daemon reads the file alone — re-pointing a runner means editing the file and restarting,
not exporting a variable. The same `BZ_HUB_URL` variable does live-target the operator's `winter hub …` client — two
consumers, two behaviors; the client obeying the variable does not mean the daemon does. Init refuses a `--hub` that
differs from the hub an existing host file names.

Change `name` through [runner settings](./deployment/runner-settings.md); the next registration shows the new label. Its
id, token, pause state, and history stay as they were. The host stores the runner's token under its id, so no token
variable needs renaming ([runner-auth.md](./deployment/runner-auth.md#the-hosts-token-store)).

## Add

A runner has no identity until the hub adds it and issues the token it proves that identity with;
[`docs/deployment/runner-auth.md`](./deployment/runner-auth.md) owns adding, where the token lives, and rotation. The
remote case changes only how each step reaches the hub.

On the runner machine, `init` registers the host, adds its runner under it, and installs both tokens in one step:

```bash
winter-fleet runner init /var/lib/blizzard/runner --hub https://hub.example.net
```

`init` binds the runner to a workspace named `workspace-local` and declares none. Declare it as a `[[workspace]]` with
`id = "workspace-local"` in `/var/lib/blizzard/runner/blizzard-host.toml` before the host's first start, or create it on
the running host with `winter runner workspace create workspace-local …`; a runner whose workspace the host does not
serve runs and claims nothing.

init uses the host token it finds — `BZ_HOST_TOKEN` in the environment, the host file's `host_token`, then the runtime
dir's `.env` — and adds a host otherwise, named after the first `[[runner]]`, writing its token to `.env` as
`BZ_HOST_TOKEN`. Every runner it adds is added under the host. When the hub's data was reset and it no longer knows the
host's token, `--allow-readd` adds the host and every runner again;
[runner-auth.md](./deployment/runner-auth.md#adding-a-runner) owns the full order.

A host and its runners belong to one tenant for as long as they exist
([tenants.md](./deployment/tenants.md#a-runner-belongs-to-one-tenant)). When you may enter several tenants at that hub,
name the host's with `--tenant <tenant_id>`, by id; init stops and lists them otherwise.

On a hub with `auth.mode = "oauth"`, the host add runs under your `winter hub login --hub-url …` session on the runner
machine, signed in as the account that runs `init`, which needs
[the Hub client](./install.md#running-the-hub-client-from-anywhere) there. Where you would rather not sign in there, add
the host from any operator machine instead and put the `BZ_HOST_TOKEN=…` line it prints in the runtime dir's `.env`
before running init:

```bash
winter hub runner-host add runner-local --hub-url https://hub.example.net --tenant <tenant_id>
```

To keep a runner added by hand instead, add it from an operator machine:

```bash
winter hub runner add runner-local --hub-url https://hub.example.net --tenant <tenant_id>
```

Add it as `runner-local`, the name a fresh `init` scaffolds, and rename it afterwards
([Point it at the hub](#point-it-at-the-hub)).

`--tenant` is needed only when you belong to several tenants.

Operator verbs take the hub by URL — `--hub-url` on each call, or `BZ_HUB_URL` in the shell. A tenant-scoped verb takes
its tenant by `--tenant` or `BZ_HUB_TENANT`. On a hub with `auth.mode = "oauth"`, `winter hub login --hub-url …` comes
first.

`add` prints the runner's id and, once, its token on a line of its own — the runner's whole credential, which the host
keeps sealed in its store and never in a file. A fresh directory has no runner with an id for
`winter-fleet runner token set` to seal the token for yet, so on the runner machine, as the service account, scaffold
the runtime dir first: `winter-fleet runner init` against an address nothing answers at writes the host file and a
migrated store and adds nothing. Set the file's `hub_url` to the hub and the `[[runner]]`'s `id` to the runner's id,
then pipe the token on stdin to `token set`:

```bash
sudo -u blizzard winter-fleet runner init /var/lib/blizzard/runner --hub http://127.0.0.1:9
# in /var/lib/blizzard/runner/blizzard-host.toml: hub_url = "https://hub.example.net", and id = "rn_…" on the [[runner]]
sudo -u blizzard winter-fleet runner token set --runner runner-local /var/lib/blizzard/runner   # the token, then Ctrl-D
```

Then run the same `winter-fleet runner init … --hub https://hub.example.net` there: it finds the sealed token, confirms
the hub knows it, and keeps that runner rather than adding another; a host init adds adopts it. Replace the token later
with `winter runner token set` ([runner-auth.md](./deployment/runner-auth.md#the-hosts-token-store)).

Give the runner its own session-signing secret too, so board sessions survive a restart: generate one with
`openssl rand -base64 48` and put it in the environment variable the `session_secret_env` key names (default
`BZ_RUNNER_SESSION_SECRET`) — the unit's `EnvironmentFile` is the natural place, since the daemon reads the runtime
dir's `.env` only for the host's token. It must be base64 decoding to at least 32 bytes — a shorter one fails config
load with an error naming the variable. Unset, the runner signs with a fresh random secret each start and logs that
sessions will not survive a restart. Never share one secret between runners: a cookie minted by one would verify on the
other.

Then start the runner with `systemctl enable --now blizzard-runner`, or `systemctl restart blizzard-runner` if the unit
already runs: the daemon reads its session secret only at start. Back up `data/secret-keys/` in the runtime dir with the
store, or supply the host's key as `BZ_HOST_SECRET_KEY` from your own secret management: the stored tokens are sealed
under it ([runner-auth.md](./deployment/runner-auth.md#the-hosts-key)).

A registered host takes more runners with no sign-in: `winter-fleet runner add <name> --project <p> --dir <runtime dir>`
adds one under the host's token and records it in the host's store, and
`winter-fleet runner retire --runner <name|id> --dir
<runtime dir>` retires one, finally. A running host is asked over
its socket and starts or drains the runner at its next tick, the others ticking on; a stopped host's store is written
directly. Neither verb edits `.env` or the host file
([runner-auth.md](./deployment/runner-auth.md#adding-and-retiring-a-hosts-runners)).
`winter-fleet runner ingest <source> --runner <name|id> --dir <runtime dir>` moves one in from another host's directory,
or from a runner directory that has not graduated, with its rows, configuration and token
([runner-auth.md](./deployment/runner-auth.md#ingesting-a-runner-from-another-store)).

## Verify

```bash
winter hub runner list --hub-url https://hub.example.net
```

The runner's row shows its id and name. It reads `never-connected` until the runner's first registration and `online`
after it (`--json` carries `last_seen_at`), and the board's fleet column agrees. After that first registration it reads
`offline` once the hub has not heard from it for `runner_offline_after_seconds`, default 300, a
[hub setting](./deployment/hub-settings.md). On the runner machine, `winter runner status` names the runner's tenant
beside its id. A runner whose token names another runner than the one its host file's `[[runner]] id` configures refuses
to work until that is put right; [runner-auth.md](./deployment/runner-auth.md#a-token-that-names-another-runner) owns
the fix.

## What distance changes

An unreachable hub is routine, not an incident — the runner rides it out; what buffers and what keeps running is
[`docs/upgrade.md`](./upgrade.md)'s contract.

Two machines upgrade at two times, so version skew becomes possible; the supported window is
[`docs/versioning.md`](./versioning.md)'s.

The host's panel is one app across every runner the host serves, opening at its root, `/`, on the board. Its tabs are
fixed — `board`, `events` and `host` — and a Runner and a Project filter narrow every page, the chosen runner carried in
the URL as `?runner=`. Beside the board, a rail shows the hub link, the host's subscriptions and environments, and the
open asks. The host page, `/host`, shows the subscriptions' usage first, then one row per runner with its bindings,
spend, harness health, hub link, gates, problems and state, the chunks it holds, and its pause and stop controls, then
the environments of each workspace and who holds them. A runner the hub's version window refuses reads `VERSION REFUSED`
on its hub link, which also names the hub's version and the window it admits, and also on the rail's hub panel; the host
page's title spells out the hub's sentence naming what to upgrade. An older per-runner link under `/runners/<id>/`
redirects to the same page filtered to that runner — a bare `/runners/<id>` to the board — and `/machine` to `/host`.

A runner whose machine-local panel is opened from a browser on another machine needs the runner-side federation
configuration owned by [`docs/deployment/human-auth.md`](./deployment/human-auth.md)'s "Federating a runner's web
surface" — the origins `public_url` must declare, and the proxy settings an off-host origin needs. A runner driven
purely by the fleet, or whose panel is only opened on its own host, needs none of it.
