# Installation

## First install

1. Create a system service account named `blizzard` with home `/var/lib/blizzard`, the shared state root the units
   declare as `StateDirectory`.
2. Install a release into a dedicated node-free virtualenv at `/opt/blizzard/venv`, the path the packaged units'
   `ExecStart` expects, from that release's hashed requirements file — the only install path; there is no package index.
   Name the version, fetch the file from the release page, check where it came from, and sync the venv to it
   ([verifying.md](../verifying.md) owns the checks):

   ```bash
   v=0.7.0
   curl -fsSLO "https://github.com/paul-gross/blizzard/releases/download/v$v/winter-fleet-$v-requirements.txt"
   gh attestation verify "winter-fleet-$v-requirements.txt" --owner paul-gross --signer-repo paul-gross/blizzard
   uv venv /opt/blizzard/venv --python 3.12
   uv pip sync --python /opt/blizzard/venv --require-hashes "winter-fleet-$v-requirements.txt"
   ```

   The file's last line names that release's own wheel by its page address and hash, and every dependency comes at the
   version and hash the release gate proved, so the one attestation check vouches for the whole install. Without `uv`:

   ```bash
   python3 -m venv /opt/blizzard/venv
   /opt/blizzard/venv/bin/pip install --require-hashes -r "winter-fleet-$v-requirements.txt"
   ```

   A hub whose store is Postgres and runs under systemd takes `winter-fleet-$v-requirements-pg.txt` instead. A runner
   machine takes the same file, at a version [versioning.md](../versioning.md#the-hubrunner-skew-window) allows against
   its hub. Release 0.7.0 is the first with these names; [upgrade.md](../upgrade.md) covers a venv that holds an older
   one. If the venv lives anywhere else, edit the units' `ExecStart` and `ExecStartPre` to the real binary path —
   systemd requires an absolute path there.
3. Seed the hub's runtime directory once, as the service account: `winter-fleet hub init /var/lib/blizzard/hub` writes
   the config scaffold, the data directory, and a store migrated to head, and is idempotent.
4. Install the units by copying [packaging/systemd/blizzard-hub.service](../../packaging/systemd/blizzard-hub.service)
   and [blizzard-runner.service](../../packaging/systemd/blizzard-runner.service) into `/etc/systemd/system`, then
   `systemctl daemon-reload` and `systemctl enable --now blizzard-hub`; `enable` is what starts it at boot.
5. Install [the Hub client](../install.md#running-the-hub-client-from-anywhere) for yourself, for the `winter hub`
   commands these pages show. Give the service account
   [the native Runner client](../install.md#giving-workers-the-runner-client) and put `winter` on the runner unit's
   `PATH`: every worker runs it.
6. With the hub answering, seed the runner's runtime directory as the service account:
   `winter-fleet runner init /var/lib/blizzard/runner` scaffolds it the same way, then adds the runner at the hub its
   config names and seals the runner's token in the host's store. Against a hub that requires sign-in, init adds both
   under the `winter hub login` session of the account that runs it, so give the service account the Hub client and sign
   in as it, or put a `WR_HOST_TOKEN` in the runtime directory's `.env` first
   ([remote-runner.md](../remote-runner.md#add)); to keep a runner an operator added with
   `winter hub
   runner add runner-local` instead, seal its token with `winter-fleet runner token set` before init
   ([remote-runner.md](../remote-runner.md#add)), and init keeps it
   ([runner-auth.md](./runner-auth.md#adding-a-runner)). Re-running init keeps the runner while the hub still knows the
   token. `init` binds the runner to a workspace named `workspace-local` but declares none: add its `[[workspace]]` to
   `/var/lib/blizzard/runner/winter-host.toml` (`id = "workspace-local"`, its `provider`, and its `[[workspace.repo]]`
   entries) before the first start, or create it once the host runs with
   `winter runner workspace create workspace-local provider='"basic"'`; until then the runner runs and claims nothing. A
   `winter` workspace that vendors `tools/winter-cli` is run as `uv run`, so `uv` must be on the `PATH` of the host's
   tool children — the unit's own, or `[tools]` `path_prepend`
   ([worker-spawn.md](./worker-spawn.md#the-worker-environment)) — and so must every other tool the workspace's `winter`
   hooks run. A workspace without that directory runs `winter` from that `PATH`, as every `winter-workspace` workspace
   does; [that provider's own steps](./runner-settings.md#workspaceprovider) come before the first start. Then
   `systemctl enable --now blizzard-runner`: its first start seals the token in the host's store under the key in
   `/var/lib/blizzard/runner/data/secret-keys/`, which you back up with the store, and later token changes go through
   `winter runner token set` ([runner-auth.md](./runner-auth.md#the-hosts-token-store)).

## Configuration and credentials

The hub's forge credentials are stored secrets, not environment variables: its work sources are records owned by
[work-sources.md](./work-sources.md), the repositories it delivers to are records owned by
[repositories.md](./repositories.md), and each names a secret owned by [secrets.md](./secrets.md) — create them with
`winter hub secret`, `source` and `repo` once the hub answers. `/etc/blizzard/hub.env` carries deployment values only.
The runner's workspace and harness bindings live in its host directory's `winter-host.toml` and carry no credentials.
The host's optional `[worker_scratch] root` and the drain procedure for changing it are described in
[Worker scratch directory](./observability.md#worker-scratch-directory).

The hub's deployment-varying values — db_url, host, port — also resolve from the environment at load, precedence CLI
flag over env var over toml over default: `WH_DB_URL` (no flag exists), `WH_HOST`, `WH_PORT`, with `--host`/`--port` on
`hub host` only; `hub host` and `hub migrate` resolve identically through `HubConfig.load`. All override variables unset
leaves the resolved config byte-identical to a toml-only load; a malformed `WH_PORT` fails with a `ConfigError` naming
the variable, from `hub init` and from every later load alike. Each variable's deprecated name — `BZ_HUB_DB_URL`,
`BZ_HUB_HOST`, `BZ_HUB_PORT` — stays accepted until its removal; with both names set to different values the load
refuses, naming the two.

`hub host` and `runner host` each take `--listening-file PATH` beside `--port`. Once the daemon is serving it writes its
URL — `http://<host>:<port>` and a newline, the port the daemon actually bound — to `PATH`, replacing the file
atomically so a reader never sees part of one. The file appears only after the daemon accepts requests, so a supervisor
or test harness can wait for it as the daemon's readiness signal. With `--port 0` the kernel picks a free port and the
file is where to read it; the serving line on stdout names the same port. The daemon does not remove the file when it
stops.

`action_pass_seconds` (default 300) in `winter-hub.toml` bounds one pass of a hub node's action, and the environment
does not override it. A node's own [`action_timeout_seconds`](./graph-node-keys.md#action_timeout_seconds) wins over it.
A pass that overruns its bound is cancelled at its next wait, answers `pending` where its action can wait and its
failure choice where it cannot, and records `hub-action-overran` ([observability.md](./observability.md)); the hub lets
go of a pass still stuck thirty seconds later, ending its turn so the branch it holds moves on.

## Runtime directories

Every verb that takes a runtime directory resolves it from three rungs, highest first: the explicit flag or argument,
then the daemon's environment variable, then the current working directory. `WH_DIR` names the hub runtime dir
(`winter-hub.toml` plus `data/hub.db`); `WR_DIR` names the runner's host directory (`winter-host.toml` plus
`data/host.db` and `host.sock`). The deprecated `BZ_HUB_DIR` and `BZ_RUNNER_DIR` stay accepted until their removal. A
directory set up by an earlier release keeps its `winter-hub.toml` or `winter-host.toml`, which is still read; with both
names present the two files must be identical. The packaged units pass `--dir` explicitly; the variables exist for
callers that cannot write a flag per invocation. Which runtime-dir flags and positionals each verb takes is that verb's
own `--help` contract.

Selectable is not shareable: the store is single-writer and each daemon migrates on boot, so aiming a second live daemon
at a runtime dir a running instance holds risks lock contention and corruption — the variable chooses a root, it does
not make one safe to share.

## Upgrades

To adopt a new release, fetch and verify its requirements file as in step 2 of [First install](#first-install), run
`uv pip sync` (or `pip install --require-hashes -r`) against it into the same venv, and `systemctl restart` both units.
`uv pip sync` leaves the venv holding exactly that file's set, so no dependency lingers from the version before. Going
back is the same with the earlier version's file, subject to the store's own rules ([rollback.md](../rollback.md)).
There is no manual migration step: each unit's `ExecStartPre` runs `migrate` before the daemon opens its store, and the
daemon refuses to start on a revision mismatch, so a forgotten migration fails loudly instead of corrupting state. A
graceful `systemctl restart` preserves in-flight work across an upgrade; [recovery.md](./recovery.md) owns that
contract.

`migrate` reads `winter-hub.toml` before touching the store, so a config the new wheel rejects fails `ExecStartPre` and
the unit never starts; make any required config edit in the same maintenance window as the wheel, before the restart.
The migrate-on-start safety story covers additive or backfill schema revisions only — not a destructive revision whose
`upgrade()` deletes rows, and not a config change the new wheel requires.

### The table-dropping migration

The `20260929_1100_drop_open_pr_facts` migration is the first in either store whose `upgrade()` drops tables, rows
included (`20260716_2206_pr_opened_idempotent` is the earliest to delete rows, only the duplicate `delivery_pr_opened`
rows its unique constraint rejects): it drops the retired `delivery_pr_opened` and `delivery_pr_closed` tables;
`downgrade()` recreates both empty and never restores the rows. No delivery path writes either table any more, so a
store the current wheel produced holds none, but the drop is unconditional and irreversible — stop the hub, then copy
its store file (sqlite `hub.db` with any `hub.db-wal` beside it, or the postgres equivalent) before restarting into a
wheel carrying it; the revision-mismatch guard cannot catch it afterward. Restore the pair as one unit — `hub.db` and
its `-wal` sidecar together — and remove any `hub.db-wal` already at the destination first, or its stale frames replay
over the restored file.

### Work sources and forge settings are records

Work sources, repositories and their credentials live in the hub's store. A hub refuses to start while its
`winter-hub.toml` still declares `[[work_source]]` blocks or its environment still sets `WH_FORGE_URL`,
`WH_FORGE_TOKEN`, `WH_FORGE_OWNER`, `WH_FORGE_BASE_BRANCH`, or a variable a block's `token_env` names. The refusal names
the remedy: before the import has run, the import command; after it, each key that remains and where it was found.

Carry a file-configured hub across with the hub stopped, on the hub host, with its old environment still set:

1. Run `winter-fleet hub migrate --dir <hub-dir>`.
2. Run `winter-fleet hub config import-legacy --dir <hub-dir>`. It creates a secret per credential, a work source record
   per block, and a repository record per repo the hub has delivered commits to, in one transaction, and lists what it
   created. It writes into the hub's only tenant; a hub holding several refuses unless `--tenant <tenant_id>` names one.
   A record the tenant already holds is skipped, never overwritten; a second run writes nothing.
3. Delete the `[[work_source]]` blocks and unset the variables.
4. Start the hub.

A hosted or config-as-code deployment can skip the import: store each credential with `winter hub secret create`, then
declare the work sources and repositories in a [configuration document](./config-documents.md) and run
`winter hub config apply`, removing the keys before the restart.

Response bodies carry no rename alias: `pm_pointers` is now `work_refs` on every chunk, queue, and envelope view; a
client reading the old name gets an empty list, not an error, so client code must change whichever path it calls.
`GET /chunks/{id}/pm-items` remains a deprecated alias for `/work-items` on both daemons — a courtesy for out-of-tree
callers, removed in 0.9; move to `/work-items`.

## Graph sync after a deploy

Run `winter hub graph sync` after every deploy, once the hub is back up: the hub resolves a minted graph per chunk from
its store and never re-reads packaged YAML, so a deploy shipping a changed graph and stopping at the restart leaves
every new chunk on the previous definition, with nothing in errors, logs, or status saying so.

`graph sync` covers every tenant in one call: the hub reconciles its packaged graphs into each open tenant, each through
that tenant's own store, and reports per tenant. It is a hub administrator's verb and takes no `--tenant`. A tenant
created later needs no sync of its own — creation mints the packaged graphs into it.

`graph sync` compares each packaged graph's fully inlined definition against the newest mint of its name and mints only
what differs, so it is safe to run unconditionally — an unchanged wheel mints nothing and churns no lineage. A mint
folds every file a graph references into the stored definition, so an edit confined to a referenced file that never
touches `graph.yaml` is a real graph change a `graph.yaml` diff misses; `winter hub graph mint --help` enumerates which
keys carry file references — diff all of them before calling a deploy complete.

A packaged graph that fails to load or validate reports failed and exits `graph sync` non-zero without stopping the
others — or the other tenants — from reconciling. Confirm a sync with `winter hub graph list --tenant <tenant_id>` — the
newest mint per name should read effective.

A graph whose newest stored definition no longer parses, with every mint of its name retired, is held: nothing is
minted, the graph reports failed, and `graph sync` exits non-zero. To lift the hold, re-enable one of its mints with
`winter hub graph enable <graph_id> --tenant <tenant_id>` and sync again, or mint the definition by hand with
`winter hub graph mint <path> --tenant <tenant_id>`.

Minting is additive: the new definition becomes effective for future resolution while every in-flight chunk stays pinned
to the definition it started under; moving one deliberately is `hub chunk migrate`, owned by
[chunk-operations/migration.md](./chunk-operations/migration.md).

Hub configuration seeds live settings; later file edits do not override stored live entries. Boot settings remain
file-configured and take effect on restart. See [hub settings](./hub-settings.md) for operational changes and
[upgrade](../upgrade.md#hub-settings-boundary) for migration and rollback.
