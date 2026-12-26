# Upgrade

Upgrading the hub is restart-based — pull a new image tag, recreate the container — with no rolling, hot-swap, or
draining path. The brief outage while the new container migrates and starts is the whole cost. What follows is the
reference compose deployment ([`docs/install.md`](./install.md)).

## Before you pull

If `init`, `migrate`, `host`, or `runner ingest` says a store is below this build's migration baseline, install the
floor release named in the error and migrate that store with that release first. Then reinstall the target release and
rerun the command. The refusal leaves the store's revision untouched; a normal pending-revision mismatch instead names
the current build's migrate command.

Read the release's **Upgrade notes** and act on whatever it asks:

```bash
gh release view v0.7.1 --repo c5xlabs/winter-fleet
```

[`docs/versioning.md`](./versioning.md) owns what counts as breaking and the floor a runner may lag its hub down to.

## Upgrading to the next release

### Each old command has a new home

`winter-fleet` carries only what runs and maintains a service on its own machine. A command that talks to a running hub
or runner moved to the native `winter hub` or `winter runner` client, and `winter-fleet` refuses it, naming that
command. Change scripts and runbooks by this map:

| Before                                                                                                                                                                                                                                                         | From this release                                                                                                                                                                                                           |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `blizzard hub` alone, `blizzard hub init`, `migrate`, `host`, `config check-forges`, `config import-legacy`, `secret rotate-key`                                                                                                                               | the same words after `winter-fleet hub`; `winter-fleet hub` alone still starts the hub                                                                                                                                      |
| no previous command                                                                                                                                                                                                                                            | `winter-fleet hub config check --dir <hub-directory>` checks the configuration file as the hub would load it, opening no store and binding no port, and exits 1 naming the problem                                          |
| `blizzard runner` alone, `blizzard runner init`, `migrate`, `host`, `host --check`, `ingest`, `store reset`, `transcript backfill`, `transcript reship`, `harness status`, `external-usage probe`, `prompt list`, `prompt get`, `prompt diff`, `prompt status` | the same words after `winter-fleet runner`; `host --check` still asks the hub to verify each token, and fails naming the hub when it cannot reach it                                                                        |
| `blizzard runner opencode compatibility`, `drive`, `attend`                                                                                                                                                                                                    | `winter-fleet runner opencode …`. The runner starts `drive` and prints `attend` from the `winter-fleet` installed beside its own interpreter, never one on `PATH`; a missing one fails the turn naming the path it expected |
| `blizzard runner tick`, `add`, `retire`, `token set`, `prompt install`, `prompt clear`, and each `workspace` and `subscription` verb, on a **stopped** host                                                                                                    | the same words after `winter-fleet runner`. Each takes the host's lock, so it is refused while another process holds the directory; `add` and `retire` still need the hub                                                   |
| the same commands while the host **runs**                                                                                                                                                                                                                      | `winter runner …`; `winter-fleet runner` refuses them while the host answers, so a failed live call never writes the stopped store instead. `tick --host` steps the host-wide pass and needs a running host                 |
| `blizzard dev check-invariants`                                                                                                                                                                                                                                | `winter-fleet dev check-invariants`, unchanged: `--runner-dir` and `--hub-dir` (with `--allow-external-db`) read stopped stores, `--hub-url`, `--dir` and `--runner-url` ask running daemons, and the two never mix         |
| any other `blizzard hub …` or `blizzard runner …` command                                                                                                                                                                                                      | `winter hub …` or `winter runner …`; `blizzard hub chunk pm` is `winter hub chunk work-items`, `blizzard runner attach` is `winter runner artifact create` and `blizzard runner pm-items` is `winter runner work-items`     |

Neither `winter hub` nor `winter runner` starts a daemon: run alone it prints help, and a request it cannot deliver
fails. `winter runner start` only releases a pause. Starting, stopping and restarting a service stay with Compose or
systemd.

### Named shell checks

Upgrade the hub first. Let chunks finish before upgrading the runner that holds their workspace. The new runner records
directory identities at acquisition and cannot run [named checks](./runner-checks.md) in an older workspace without that
record. Stop the runner host, back up its store and run `winter-fleet runner migrate --dir <host-directory>` before
restarting. A downgrade that would remove shell support is refused while shell nodes remain in stored graphs.

### Sign-ins move to the state folder

The clients now save hub sign-ins in `$XDG_STATE_HOME/winter/fleet/sessions.json`, which is
`~/.local/state/winter/fleet/sessions.json` when `XDG_STATE_HOME` is unset or not an absolute path. Once the old files
are deleted, a config folder kept in git holds no live token. On macOS the file stays in
`~/Library/Application Support/winter/fleet/`. Only a macOS user who set `XDG_CONFIG_HOME` sees the file move there from
under that folder.

Nothing needs doing: while the new file does not exist, the clients read the first that exists of
`<config home>/winter/fleet/sessions.json` and `<config home>/blizzard/sessions.json`, and never write either. The next
sign-in, or sign-out of a saved session, carries every saved session into the new file. After that, the old files can be
deleted.

**Going back to an older release.** An older release reads only the config folder, so it does not see a sign-in made
after the upgrade, and may need a new sign-in.

### The default graph is a tenant setting

The graph that work ingested without one lands on is now named by the tenant setting `default_graph`, and the packaged
triage graph is named `default`. Run `winter-fleet hub migrate` as for any hub upgrade: it sets `default_graph` to
`default-delivery` for each tenant that has ever minted a graph of that name, so the tenant keeps ingesting onto that
graph, with its customizations and retirements, and nothing needs doing. Every other tenant starts on `default`. No
stored graph is renamed, so chunks pinned to `default-delivery` and `graph:default-delivery` targets keep working.

A tenant on `default-delivery` moves to the packaged name with `winter hub settings unset default_graph`, and back with
`winter hub settings set default_graph default-delivery`. The next ingest mints the packaged triage graph under the new
name if no graph has had it; no chunk moves. `winter hub graph sync` reconciles the packaged triage graph under whatever
name the setting holds.

**Going back to an older release.** Walk the hub store back with `winter-fleet hub migrate --down` to the older
release's revision first: the walk back drops the setting. The older release ingests onto `default-delivery` again; a
tenant that had moved to another name finds its graph of that name still stored but no longer the default.

## Upgrading to 0.7.0

### The package and its command are named `winter-fleet`

The Python distribution `blizzard` is now `winter-fleet`, and so is the command that runs and maintains the services:
`blizzard hub host` is `winter-fleet hub host`, `blizzard-runner migrate` is `winter-fleet runner migrate`. `blizzard`,
`blizzard-hub` and `blizzard-runner` still work and name their replacement on stderr; they are removed in 0.9.
Directories, units, the image and the store are unchanged; settings and files take new names beside the old ones, below.

An image upgrade needs nothing here. In a virtualenv, the old distribution must go before the new one arrives, because
both own the files of the three old commands. With the services on it stopped, either command does that:

- With `uv`, the sync removes it:

  ```bash
  uv pip sync --python /opt/blizzard/venv --require-hashes "winter-fleet-$v-requirements.txt"
  ```

- With `pip`, remove it first; `pip install` alone would leave both:

  ```bash
  /opt/blizzard/venv/bin/pip uninstall -y blizzard
  /opt/blizzard/venv/bin/pip install --require-hashes -r "winter-fleet-$v-requirements.txt"
  ```

Then start the services again.

The release's requirements files and the wheel carry the new name too, so a script that downloads
`blizzard-<version>-requirements.txt` asks for `winter-fleet-<version>-requirements.txt` from here on. Change your units
and scripts to the new command before 0.9; the [packaged units](../packaging/systemd/) already have it. Python code that
imports `blizzard` imports `winter_fleet`.

Going back to a release before 0.7.0 is the same move the other way, after any store downgrade
[`rollback.md`](./rollback.md) asks for. That release's requirements file still carries the old name:

```bash
uv pip sync --python /opt/blizzard/venv --require-hashes "blizzard-$old-requirements.txt"
# or, with pip
/opt/blizzard/venv/bin/pip uninstall -y winter-fleet
/opt/blizzard/venv/bin/pip install --require-hashes -r "blizzard-$old-requirements.txt"
```

### Settings and files take Winter names

Each setting, file and header that carried the Blizzard name has a Winter one. The old names still work until 0.9, so
nothing has to change to upgrade; rename each one in place before 0.9. Give a setting one name: both names set to
different values, or both files present with different contents, stops the process with an error naming the two sources.
A command that writes one of the files needs it present under a single name: remove the old file before the write. The
keys inside the files keep their names.

| Old                                                                    | New                                                                            |
| ---------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `BZ_HUB_DIR`, `BZ_HUB_HOST`, `BZ_HUB_PORT`, `BZ_HUB_DB_URL`            | `WH_DIR`, `WH_HOST`, `WH_PORT`, `WH_DB_URL`                                    |
| `BZ_HUB_SECRET_KEY`, `BZ_HUB_SECRET_KEY_PREVIOUS`                      | `WH_SECRET_KEY`, `WH_SECRET_KEY_PREVIOUS`                                      |
| `BZ_EGRESS_PATH_KEY`, `BZ_OAUTH_GITHUB_SECRET`                         | `WH_EGRESS_PATH_KEY`, `WH_OAUTH_GITHUB_SECRET`                                 |
| `BZ_FORGE_URL`, `_OWNER`, `_BASE_BRANCH`, `_TOKEN`                     | `WH_FORGE_URL`, `_OWNER`, `_BASE_BRANCH`, `_TOKEN`                             |
| `BZ_HUB_URL`, `BZ_HUB_TENANT`                                          | `WH_URL`, `WH_TENANT`                                                          |
| `BZ_RUNNER_DIR`, `BZ_RUNNER_URL`                                       | `WR_DIR`, `WR_URL`                                                             |
| `BZ_RUNNER_HOST`, `BZ_RUNNER_PORT`, `BZ_RUNNER_PUBLIC_URL`             | `WR_HOST`, `WR_PORT`, `WR_PUBLIC_URL`                                          |
| `BZ_RUNNER_GATES`, `BZ_RUNNER_PROMPT`, `BZ_RUNNER_ENV_PASSTHROUGH`     | `WR_GATES`, `WR_PROMPT`, `WR_ENV_PASSTHROUGH`                                  |
| `BZ_RUNNER_SESSION_SECRET`, `BZ_TRANSCRIPTS_ROOT`, `BZ_HARNESS_BINARY` | `WR_SESSION_SECRET`, `WR_TRANSCRIPTS_ROOT`, `WR_HARNESS_BINARY`                |
| `BZ_HOST_TOKEN`, `BZ_HUB_TOKEN_<NAME>`                                 | `WR_HOST_TOKEN`, `WR_HUB_TOKEN_<NAME>`                                         |
| `BZ_HOST_SECRET_KEY`, `BZ_HOST_SECRET_KEY_PREVIOUS`                    | `WR_HOST_SECRET_KEY`, `WR_HOST_SECRET_KEY_PREVIOUS`                            |
| `BZ_LOG_FORMAT`, `BLIZZARD_STRICT_CONFIG`                              | `WH_LOG_FORMAT` and `WR_LOG_FORMAT`, `WH_STRICT_CONFIG` and `WR_STRICT_CONFIG` |
| `BLIZZARD_TRACE_DEBUG`, `BLIZZARD_TRACE_SEND_CAP_MS`                   | `WH_TRACE_*` for `winter hub`, `WR_TRACE_*` for `winter runner`                |
| `BLIZZARD_HUB_IMAGE`, `BLIZZARD_SITE_ADDRESS`                          | `WH_IMAGE`, `WH_SITE_ADDRESS`                                                  |
| `BLIZZARD_HTTP_PORT`, `BLIZZARD_HTTPS_PORT`                            | `WH_HTTP_PORT`, `WH_HTTPS_PORT`                                                |
| `blizzard-hub.toml`, `blizzard-host.toml`                              | `winter-hub.toml`, `winter-host.toml`                                          |
| `<config home>/blizzard/sessions.json`                                 | `<config home>/winter/fleet/sessions.json`                                     |
| `X-Blizzard-Door`                                                      | `X-Winter-Door`                                                                |

A setting read by both roles has a name under each prefix, and each process reads only its own. A `client_secret_env` or
`egress.path_key_env` naming either spelling of a default secret variable reads both.

A root initialized earlier keeps its `blizzard-hub.toml` or `blizzard-host.toml`, and the services read and write it. To
rename it, stop the service and move the file, keeping its owner and mode:

```bash
mv /var/lib/blizzard/hub/blizzard-hub.toml /var/lib/blizzard/hub/winter-hub.toml
```

The clients read `blizzard/sessions.json` while `winter/fleet/sessions.json` does not exist and never write it, so a
saved sign-in carries over on its own. The first sign-in or sign-out writes the new file. The next release moves it to
the state folder ([Sign-ins move to the state folder](#sign-ins-move-to-the-state-folder)). A host's `.env` keeps the
token name it holds; `init` writes `WR_HOST_TOKEN` into a new one.

For Compose, rename the four `BLIZZARD_*` variables in `.env` and, from the deployment directory, run `./preflight.sh`
before every `docker compose up` (pass it the same `--env-file` you pass Compose, if any); it refuses a pair given two
values before any container starts. The new `compose.yaml` mounts `./winter-hub.toml`: carry your edits of
`blizzard-hub.toml`, such as `trusted_proxies`, into `winter-hub.toml`, then delete `blizzard-hub.toml`. `preflight.sh`
refuses to go on while only the old file is there.

**Going back to a release before 0.7.0 after renaming.** An older release reads only the `BZ_` and `BLIZZARD_` names,
`blizzard-hub.toml`, `blizzard-host.toml` and `blizzard/sessions.json`. Before downgrading, put back the old name of
each setting and file you renamed, or keep the old names until you have accepted 0.7. For Compose, go back with the
older release's `compose.yaml` as well as its image: the new one hands the hub `WH_DB_URL` and mounts `winter-hub.toml`,
which an older image ignores, so it would start on a fresh SQLite store and a scaffolded config.

### Workers run the native Runner client

Before upgrading the hub,
[give every runner host's workers the Runner client](./install.md#giving-workers-the-runner-client). An upgraded hub's
instructions name `winter runner` whatever release the runner is on, so a host without it fails its workers' questions
and submissions with `command not found`, and an upgraded runner loses their heartbeats too. Keep `blizzard` on the
host's `PATH` for prompts minted before the upgrade.

Hook files written when a host was set up keep calling `blizzard runner`, which still works. To switch them, stop the
host and refresh each file that is in effect:

| In effect                                    | To switch it                                                                                      |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| a Claude Code bundle's composed settings     | nothing: the upgraded host composes them again when it starts                                     |
| the default `worker-settings.json`           | re-run `winter-fleet runner init <dir>`, which also erases any edit made to the file              |
| a `worker_settings_path` of your own         | replace `blizzard runner` with `winter runner` in it; `init` never writes it                      |
| OpenCode 1's `plugins/blizzard-heartbeat.ts` | re-run `winter-fleet runner init <dir>`; it writes the plugin for a `[[runner]]` in the host file |

For a runner the host file does not declare, make the same replacement in its file by hand.

### Runners below 0.6 are refused

The hub↔runner floor rises from 0.5 to 0.6, so the hub refuses a runner older than 0.6. Before the hub takes this
release, move every runner host still on 0.5 onto 0.6, the hub's current line; a runner newer than the hub is refused
too, so a hub still on 0.5 moves to 0.6 before its runners do. Then upgrade in the usual order: the hub, with the
`winter hub` clients, then the runner hosts.

A runner that lags is refused at registration with `409 RunnerVersionRefusal`, and the runner halts. Upgrade that host
and restart its runner; nothing on the hub needs to change. The hub no longer serves a 0.5 runner the claim refusals,
binding `agents` and declining `lever` it released; every runner reads the published forms.

### Repository and work-source warnings removed

The repository and work-source responses no longer carry `warnings`, which was always empty. Stop reading it. A 0.6
`winter hub` client's `repo` and `source` verbs fail against this hub, since they require `warnings` in the summary they
read, so upgrade the client with the hub.

## Upgrading to 0.6.0

### Request actor fields removed

The `blizzard hub` verbs no longer accept `--by`, except `blizzard hub finding supersede --by`, which names the
absorbing finding. Before upgrading the CLI, remove `--by` from each script: the option now fails with a usage error.
The hub requests no longer declare `by`, `answered_by` or `resolved_by`; the hub ignored them and records the signed-in
caller, so a client that still sends one is unaffected. The response fields that report who acted are unchanged.

### Config apply warnings removed

The response of `POST /api/config/apply` no longer carries `warnings`, which was always empty. Stop reading it.

### Repositories and work sources name only a credential

This release removes what 0.5 kept beside the credential while it deprecated naming one by its secret. A repository and
a work source name how they authenticate only with `credential`, an id or a slug. Each removed surface and its
replacement:

- `secret_name` on a repository, and `secret` on a work source, leave the create and edit requests and the responses. A
  write that sends one is refused `422 field_moved_to_credential` at the field, whether or not it also names
  `credential`, and a create naming no credential is refused at `credential`. Read `credential_id`, `credential_slug`
  and `credential_name` instead.
- `blizzard hub repo create` and `edit`, and `blizzard hub source create` and `edit`, lose `--secret`, and
  `blizzard hub source edit` loses `--clear`: pass `--credential`. A 0.5 CLI's `blizzard hub repo` verbs fail against
  this hub, since they require `secret_name` in the repository they read, so upgrade the CLI with the hub.
- Version 2 of the configuration document is retired. `POST /api/config/apply` refuses any `version` but 3, a missing
  one included, with `422 config_version_retired`, and `GET /api/config/export` and `/api/config/schema/{kind}` answer
  version 3 by default and refuse any other version the same way. `blizzard hub config export` prints version 3 by
  default.
- The hub store drops `repositories.secret_name` and `work_sources.secret_name`, and holds every record's
  `credential_id` to a credential of its own tenant. Moving a credential to another secret records one change, on the
  credential, and no longer one on each record that uses it.
- The `warnings` list on the repository and work-source responses is always empty, and is deprecated.

Before the move, carry every kept configuration document onto version 3 with `blizzard hub config export --version 3` on
the running hub, and every runbook or script onto `--credential`. Then find each repository and work source that names
no credential: `blizzard hub repo show` and `blizzard hub source show` print `credential -` for one, and a hub that ran
`blizzard hub config import-legacy` holds such records. Name one with `blizzard hub repo edit <slug> --credential` or
`blizzard hub source edit <slug> --credential` on the running release. A store whose repository or work source, retired
ones included, names no credential, a missing one, or another tenant's refuses the migration, naming each record.

To go back, walk the hub store down on this image first ([`docs/rollback.md`](./rollback.md)): the downgrade fills each
record's secret column from its credential.

### Numeric placement removed from queue and backlog moves

`blizzard hub queue move CHUNK_ID POSITION` and `blizzard hub backlog move CHUNK_ID POSITION` no longer accept the
numeric `POSITION`; it is refused with guidance before any request is sent. Before upgrading the CLI, change each script
that passes one. The index counted the list with `CHUNK_ID` left out: replace `POSITION 0` with `--front`, and any other
index `N` with `--after` the chunk at index `N - 1` of that list. `--before`, `--between AFTER BEFORE` and
`--gap LEFT RIGHT` are also available. The `POST /api/queue/position` and `POST /api/backlog/position` routes are
unchanged.

The hub↔runner floor rises to 0.5, the first line that shipped the deprecation: a hub no longer accepts runners of 0.4
or earlier, so upgrade every runner to 0.5 or later before upgrading the hub past this change.

### Environment demand and check directories

Back up the hub store and configuration, then run `blizzard hub migrate` with the new release before starting the hub.
Existing chunks receive an environment demand of one. Upgrade the hub before starting upgraded runners: an older hub
does not report the route occupancy an upgraded runner needs, so that runner holds affected work rather than assuming
one environment. Older host reports admit only demand one until the upgraded host reports its workspace limits.

Before starting an upgraded runner, back up its host store and run `blizzard runner migrate --dir <host-directory>`.
Check any workspace provider that supports multiple environments: it must report a nonempty spawn root or host
configuration loading refuses it. Node checks now run from that spawn root when it is present, rather than the first
environment workdir; review relative `checks_cwd` values and check commands for the new base. A provider without a spawn
root still uses its single environment's workdir. See [worker spawn](./deployment/worker-spawn.md) and
[runner settings](./deployment/runner-settings.md).

## Upgrading to 0.5.0

### Store baseline at 0.4.1

Both stores' migration histories up to 0.4.1 are folded into one baseline revision each: this release migrates a hub or
runner store at 0.4.1 or later, and refuses an older one as below its baseline. Migrate an older store with 0.4.1 first,
as [Before you pull](#before-you-pull) says.

### Runner settings move to the store

Before starting the new runner, stop the host and back up its store and host file together. Migrate the store with the
new release's `blizzard runner migrate --dir <host-directory>` command; startup does not migrate it. On each start, each
identified runner seeds explicitly authored live runner settings from its file where no stored entry exists. A key newly
authored in the file can therefore be seeded on a later start; omitted keys use defaults. Check the result with
`blizzard runner settings get --runner <id>` after startup. Existing store entries and explicit unsets win: editing a
previously seeded file value later does not change it. Change stored settings with the settings CLI or API
([runner settings](./deployment/runner-settings.md)).

Boot-only runner settings remain file-owned.

Retirement can retain an unconfigured identity with settings or history, causing the existing wrong-store guard to
refuse a sibling's startup. Stop the owned host and use
`blizzard runner store reset <host-directory> --runner <retired-runner-id>` to archive that identity and its scoped rows
before restarting the siblings; its outbox counters stay in the original store. This does not reinstate a retired
runner; do not treat archive ingest as reinstatement.

Keep the pre-upgrade backup until the upgrade is accepted. Rolling back to an older release cannot preserve or apply
settings changes made only in the new store: restore the matching pre-upgrade store and file if rolling back, and
reconcile any work or settings changes made since that backup before resuming. Preserve archives separately.

### Host settings move to the store

The host's live top-level keys — `tick_seconds`, `[transcripts]`, `[worker_stdout]`, the live `[tracing]` keys and
`[tools]` — now live in a host settings record in the runner store, seeded from the host file at each start where the
record holds no entry. Once a key is seeded, editing it in the file changes nothing: change it with
`blizzard runner settings set <key> <value> --host`, or the host settings API
([the host's settings](./deployment/runner-settings.md#the-hosts-settings)). Check the seeded record with
`blizzard runner settings get --host`.

Move `BZ_RUNNER_TICK_SECONDS` into the host file as `tick_seconds = <seconds>` before upgrading, and unset the variable.
A host whose file states no `tick_seconds` seeds the variable's value on its first start, so it keeps ticking at the
same interval, and warns while the variable stays set.

Without explicit `[tools]`, the first start seeds the profile the runners agree on, when it is not empty, as the host's
`tools.*` entries. Review it with `get --host` after the upgrade; from then on it no longer follows the runners' file
values.

The host record arrives in the same `blizzard runner migrate` as the runner settings above. Rolling back cannot apply
host settings changes made only in the new store: restore the pre-upgrade store and file together.

### Runner hub tokens move into the host store

Stop the host, back up its store, host file and `.env` together, and migrate the store with the new release's
`blizzard runner migrate --dir <host-directory>` before starting it; startup does not migrate it. The first start then
seals each identified runner's hub token in the host store, under the host's key: from `BZ_HUB_TOKEN_<NAME>` in the
process environment, the host file's `[hub_tokens]`, or `BZ_HUB_TOKEN_<NAME>` in `.env`, the first that holds one. An
offline `blizzard runner tick` imports the same way. After that, edits to those sources are no longer read: the host
warns at start while one still holds a token, and a token changes only through `blizzard runner token set`
([runner-auth.md](./deployment/runner-auth.md#the-hosts-token-store)). The sources stay readable, for that import only,
until they are removed.

The first sealing verb mints the host's key into `data/secret-keys/` in the host directory. Back that directory up with
the store, or supply the key as `BZ_HOST_SECRET_KEY` from your own secret management before the first start: without the
key, each runner refuses until its token is set again ([The host's key](./deployment/runner-auth.md#the-hosts-key)).

To roll back, restore the pre-upgrade backup, or downgrade the store ([rollback](./rollback.md)), which drops the token
table. `.env` and the other sources still hold every token they held before the upgrade, but a token set with
`runner token set` or moved in by `runner ingest` since then lives only in the store: put it back in `.env` as
`BZ_HUB_TOKEN_<NAME>` before rolling back, or enroll the runner again with `blizzard hub runner enroll <id>` afterwards.

### Runners become records in the host store

From this release a host's runners are records in its store, added and retired through `blizzard runner add` and
`retire` or the host's `POST /api/host/runners` routes, and neither verb writes `.env` or the host file. Migrate the
store with the new release's `blizzard runner migrate --dir <host-directory>` before starting it. The first start
records every identified `[[runner]]` of the host file as one of the host's runners, in one transaction, so a host keeps
its file runners. From then on a `[[runner]]` removed from the file no longer retires its runner: retire it with
`blizzard runner retire`. A `[[runner]]` of a retired runner is no longer read, and the host warns of it at each start
until it is removed. `runner add` no longer creates `runners/<name>/`.

Walking back to an earlier release strands each runner added since through the API or `runner add`: the older host reads
its runners from the host file alone, and such a runner has no `[[runner]]` and no token in `.env`. Retire each at the
hub with `blizzard hub runner retire <id>` and add it again on the older release, or add its `[[runner]]` and
`BZ_HUB_TOKEN_<NAME>` by hand before walking back ([rollback](./rollback.md)).

### Workspaces and subscriptions become records in the host store

From this release a host's workspaces and subscriptions are records in its store, seeded from the host file's
`[[workspace]]` and `[[subscription]]` once, at the first start that finds no record of that key. Migrate the store with
the new release's `blizzard runner migrate --dir <host-directory>` before starting it. After that first seed, editing a
seeded `[[workspace]]` or `[[subscription]]` in the file changes nothing, and removing one retires nothing: change one
with `blizzard runner workspace` or `blizzard runner subscription` and their `create`, `edit`, `retire` and `enable`
verbs, or the host's routes ([runner-auth.md](./deployment/runner-auth.md#the-hosts-workspaces-and-subscriptions)). A
running host takes each change up at its next tick, with no restart. A workspace prompt set through the panel or
`blizzard runner prompt` before the upgrade becomes that workspace's `prompt` at the first seed — only for a workspace
the host file declares. A host that relied on the default `workspace-local` and creates it after the upgrade loses its
override: before upgrading, read it with `blizzard runner prompt status` and state it in the `[[workspace]]` you add, or
set it again once the workspace is created.

There is no default workspace any more. A host whose file declares no `[[workspace]]` used to serve `workspace-local`
anyway; it now serves none, and a runner bound to a workspace the host does not serve keeps running and claims nothing
through that binding. `blizzard runner init` still binds its runner's projects to `workspace-local` but no longer writes
a `[[workspace]]`, and no longer reads `BZ_WORKSPACE_ROOT`, `BZ_WORKSPACE_ENVS`, `BZ_WORKSPACE_PROMPT`,
`BZ_WORKSPACE_PROMPT_PACKAGE` or `BZ_BASE_BRANCH`. Before upgrading, add a `[[workspace]]` for every workspace a
`[[runner]]` binds, `id = "workspace-local"` for a host whose file declares none, or create it after the upgrade with
`blizzard runner workspace create <id> KEY=VALUE…`. Script any `init` that relied on `BZ_WORKSPACE_*` to write the
`[[workspace]]` itself.

A runner settings write that binds a workspace or names a subscription the host does not hold is refused, where it used
to halt the runner. Rolling back strands every record created or edited only in the store: restore the pre-upgrade store
and host file together ([rollback](./rollback.md)).

### Hub settings boundary

Back up the hub store and its configuration file before upgrading. Run `blizzard hub migrate` with the new release
before starting the hub; the compose entrypoint runs the migration on startup. The first upgraded host start seeds each
explicitly stated live (`pass`) file key that has no stored entry into the hub settings store. Live keys with neither a
stored entry nor a stated file value use their declared defaults. Later starts can seed a newly stated live key only if
it still has no entry; file edits never override an existing live entry. An unset live setting leaves a durable default
entry, so a later file value does not resurrect it.

Manage live values with [hub settings](./deployment/hub-settings.md). Boot settings are not stored in that record or
writable through the API: file, environment and flags are read on each restart, as appropriate to each setting.

Before rolling back to a release that reads the file instead of stored settings, export the live values with
`blizzard hub admin settings export > hub-settings.toml` while the upgraded hub is still running. Copy the intended
values into `blizzard-hub.toml`, preserving the boot configuration and any other file-only material. Export omits absent
and unset entries, but includes explicitly set values even when equal to their declared defaults: remove or replace any
old file values for omitted keys with the intended defaults. It is a values-only export, not a complete file or
replacement snapshot. Check the resulting file before rolling back; the older hub cannot read the new settings entries.
Follow [rollback](./rollback.md) for the store downgrade.

### Runners below 0.4 are refused

The hub↔runner floor rises from 0.2 to 0.4, so the hub refuses a runner older than 0.4. This reverses the usual
hub-first order: move every runner host onto 0.4 or later before the hub takes this release.

A runner that lags is refused at registration with `409 RunnerVersionRefusal`, and the runner halts. Upgrade that host
and restart its runner; nothing on the hub needs to change.

The same release drops the `hub_exec_slot` table, so a hub step run before turns loses its slot-keyed `hub exec` spans.
To go back, walk the hub store down on this image first ([`docs/rollback.md`](./rollback.md)); the downgrade recreates
the table empty.

It also removes the surfaces 0.3 deprecated, which only a hub node's `run:` script used. A hub node runs no commands
since 0.3, so a hub that has carried every node onto an action ([Hub nodes run no commands](#hub-nodes-run-no-commands))
loses nothing it still uses. Each removed surface and what replaced it:

- `POST /api/chunks/{chunk_id}/hub-markers` is gone: a hub node's action records its own markers.
- `POST /api/chunks/{chunk_id}/garden-delivery` is gone: the `garden-deliver` action delivers a routine run's delta and
  proposals.
- `POST /api/chunks/{chunk_id}/review-findings-delivery` is gone: the `record-findings` action records a review's
  deferred findings.
- The hub store's `graph_nodes.run` column is dropped: a hub node is taken by its `action`, and a command the carry-over
  could not translate is kept in `graph_nodes.legacy_run`.
- `blizzard hub record-marker` is gone: a hub node's action records its own markers.
- A `bounce-envelope` artifact's `step` is gone: a bounce names the `action` whose pass answered it.
- The hub's `data/hub_workdirs` directory is gone: the hub removes it on boot, and nothing replaces it, since a hub node
  runs no command that needs a scratch clone.
- The `blizzard.hub.run_step.name` and `blizzard.hub.run_step.exit_code` span attributes leave the trace contract, which
  rises to schema 4: read `blizzard.hub.action.name` and `blizzard.hub.action.choice` on the `hub action pass` span
  ([Upgrading from trace schema 3](./deployment/tracing.md#upgrading-from-trace-schema-3)). Each of these answered only
  a script, and a client still calling a removed path or command is answered as an unknown one.

### Forges replace the address fields

This release removes what 0.4 kept beside the forge while it deprecated the old way of naming one. A repository and a
work source name their forge only with `forge`, an id or a slug, and the forge alone carries the API and web origins.
Each removed surface and its replacement:

- `forge_api_url` on a repository, and `api_base` and `web_base` on a work source, leave the create and edit requests
  and the responses. A write that sends one is refused `422 field_moved_to_forge`, naming the forge that carries it: set
  the origin on that forge and name it with `forge`. Read `forge_id`, `forge_slug` and `forge_name` instead.
- A repository or work-source create without `forge` is refused `422 forge_required`; a work source no longer defaults
  to the `https://api.github.com` forge.
- `blizzard hub repo create` and `edit` lose `--forge-api-url`, and `blizzard hub source create` and `edit` lose
  `--api-base`, `--web-base`, `--clear api-base` and `--clear web-base`: pass `--forge`.
- Version 1 of the configuration document is retired. `POST /api/config/apply` refuses any `version` but 2, a missing
  one included, with `422 config_version_retired`, and `GET /api/config/export` and `/api/config/schema/{kind}` answer
  version 2 by default and refuse `version=1` the same way. `blizzard hub config export` already exported version 2.
- The `config-old-field-used` event no longer records a forge address field; it records a repository or work-source
  write that names its credential by `secret_name` or `secret` alone.
- The hub store drops `repositories.forge_api_url`, `work_sources.api_base` and `work_sources.web_base`, and holds every
  record's `forge_id` to a forge of its own tenant.
- The `warnings` list on the configuration apply response is always empty, and is deprecated. On a repository or
  work-source write it carries one entry per old secret field the write leaned on.

Before the move, carry every kept configuration document onto version 2 (`blizzard hub config export` writes one from
the running hub) and every runbook or script onto `--forge`. A store whose repository or work source names no forge, a
missing one, or another tenant's refuses the migration, naming each record; repoint each with `--forge` on the running
release first.

To go back, walk the hub store down on this image first ([`docs/rollback.md`](./rollback.md)): the downgrade fills the
three columns from each record's forge. It refuses a tenant holding one work-source provider and locator on two forges,
naming each pair; change the locator of one of each pair by hand, then walk down again.

## Upgrading to 0.4.0

### Store baseline at 0.2.0

Both stores' migration histories up to 0.2.0 are folded into one baseline revision each: this release migrates a hub or
runner store at 0.2.0 or later, and refuses an older one as below its baseline. Migrate an older store with 0.2.0 first,
as [Before you pull](#before-you-pull) says.

### Hub steps take turns on their flows

The hub now takes every hub step as a turn on the flows the step holds, one per repository branch, where it ran one hub
step at a time across the fleet:

- Landings onto different branches run side by side, and a garden delivery or a review's findings no longer wait behind
  any landing.
- A chunk's landing no longer needs its runner. `hub-advance` no longer runs a step: it wakes the hub, answers
  `ran: false`, and says in its detail where the visit stands.
- Stopping, restarting or completing a chunk mid-pass lets that pass finish, and its branch stays held until it does.
- A step cut off at its deadline three times running escalates to a person with the cause `hub-action-stuck`.
- A chunk paused at a hub node no longer lands while it is paused: it waits for its resume.

The last is the one change that asks something of you. A chunk paused at a hub node when you install this release lands
only once someone resumes it, with `blizzard hub chunk resume <id>`. A chunk you leave paused keeps its place at its
node and takes no turn until then.

## Upgrading to 0.3.0

### Usage-limit brake carry-over

A usage limit no longer engages a runner's brake; it holds the subscription's usage-limit floor, which opens on its own
([`docs/deployment/spend.md`](./deployment/spend.md#usage-limits)). Upgrading does not clear a brake a usage limit
engaged before it: such a runner stays braked, its reason still reading `usage limit: …`, until you run
`blizzard runner start --runner <id>` for it. From then on the floor holds it while its subscription is exhausted, and
its parked leases resume when the floor opens.

### Caps count estimated spend

Both `[runner.cost]` caps now trip on billed plus estimated spend
([`docs/deployment/spend.md`](./deployment/spend.md#the-two-caps)), where they read billed spend alone before. A cap set
against billed spend only can now trip early on a runner that spends a subscription. Before upgrading, review each
runner's `runner_ceiling_usd` and `chunk_cap_usd` against its recent `~`-marked spend in `blizzard hub status`, and
raise any cap that recent figure would cross.

### Runner-only tracing keys in the hub's configuration

`worker_programs`, `worker_program_services` and `harness_telemetry` configure the runner's receiver; the hub never read
them. If `blizzard-hub.toml`'s `[tracing]` table carries any of them, delete them, or move them to `blizzard-host.toml`
where the runner reads them. The hub refuses to start with one present, and its error names `blizzard-host.toml`.

### Hub nodes run no commands

A hub node now takes an action and runs no `run:` command. The hub store's migration carries every stored hub node onto
the action its `run:` named: `land_pr_ci`, `land_default` and `land_ff` onto `land`, `review_deliver` onto
`record-findings`, `garden_deliver` onto `garden-deliver`, and an empty `run:` onto `pass`. A chunk pinned to a carried
version keeps its version and lands through `land`, which waits on the pull request's checks. A hub node with no
`poll_timeout` waits three hours. Minting a graph whose hub node names `run:` is refused with a 422 naming `action:`;
rewrite such a graph onto an action before minting it again.

A `run:` the migration cannot carry, such as a command of your own or two steps on one node, is kept on the node as its
`legacy_run` and never runs. Each live chunk standing at such a node, or reaching one, is escalated `needs_human` with
cause `hub-action-missing`, naming the node and the command. A carried version that answers a choice its graph never
routed escalates the chunk with cause `unroutable-outcome`, naming the choice. After recreating the hub:

1. Read the migration's warnings. The entrypoint's migrate logs one `store migration warning` line for each node it
   could not carry, naming the graph's id, name and mint time, the node and the tenant:

   ```bash
   docker compose logs hub | grep 'store migration warning'
   ```

   No line means every stored node was carried.
2. List the escalated chunks with `blizzard hub events --severity critical`, and look for the cause
   `hub-action-missing`.
3. Move each one onto a graph whose node names an action with `blizzard hub chunk restart <chunk> --to-graph <graph>`
   ([`docs/deployment/control-verbs.md`](./deployment/control-verbs.md#restart)), or stop it. A plain restart onto the
   same version escalates again.

To go back to an older release, walk the hub store down on this image first ([`docs/rollback.md`](./rollback.md)). The
older hub then runs each node's untouched `run:` again. A chunk escalated meanwhile stays escalated.

## Upgrading to 0.2.0

`0.2.0` is reached from `v0.1.0-rc.1` or any `edge` build, stepping through no intermediate release, since none exists.
Every boundary below therefore applies at once, and one sequence satisfies all of them: let the chunks in flight finish,
stop every runner, and take a hub store backup ([`docs/backup.md`](./backup.md)); install the `0.2.0` runner software on
every runner, leaving each stopped; upgrade the hub, which migrates on boot; then start the runners. The runners are
upgraded before the hub deploys, as the subscription-usage boundary needs, and none runs against the hub until it is on
`0.2.0`, as the runner-identity boundary needs.

### Subscription-usage response boundary

One release removes `RunnerView.external_subscription_usage` — the singular usage response — leaving the per-slug
`subscriptions` collection as the only subscription surface. The release that does it marks the removal under **Breaking
changes**, and its **Upgrade notes** name the hub version that drops the field and the minimum runner version that
reports per-subscription samples; read those before pulling, because the two facts below are what make this boundary
safe to cross.

**Order.** Upgrade every runner to slug-carrying, per-subscription reporting **before** deploying the hub, because the
hub rejects a slug-less sample rather than defaulting it; a runner left behind is not supported against the upgraded
hub. API clients must read `subscriptions`; the removed field is gone from `openapi/hub.openapi.json` and the generated
TypeScript client in the same release.

**If a runner is still pre-boundary.** Its usage samples carry no `slug`, and the hub **rejects** them — it does not
silently discard them. Each rejected sample is named in the batch ack, and the runner logs `hub rejected buffered fact`
at error severity once per sample interval. That log is the signal, not a new fault: the drain acks and moves on rather
than wedging, so nothing backs up and no other traffic is affected. The runner's subscription block stays empty on the
board for as long as it lasts.

**Getting back.** The condition clears on its own the moment that runner is upgraded — there is no hub-side cleanup and
no data to repair. Confirm the runner is reporting again with `blizzard runner external-usage probe <slug>`
([`docs/deployment/spend.md`](./deployment/spend.md)), then check that the subscription reappears on the runner's board
panel.

**A separate case.** A sample that *does* carry a slug but whose windows are unusable is accepted, not rejected: the bad
windows are dropped at intake and the subscription renders **present with no windows**, which is not the same as a
pre-boundary runner's absent block. Both are logged at warning severity on the hub with the runner and slug.

**`sampled_at` can be null.** `SubscriptionUsageView.sampled_at` is now nullable: for a miss-only subscription row — one
with no successful sample, whose credential has lapsed — it is `null`, and `condition` carries the reason. This is
deliberate and counts as breaking on the HTTP API, so an API client that reads `sampled_at` as always present must
handle null and read `condition` in that case.

### File-configured work sources boundary

A hub crossing into store-held work sources refuses to start while its `blizzard-hub.toml` keeps `[[work_source]]`
blocks or its container environment keeps `BZ_FORGE_*` variables. Carry them into records before recreating the
container — [`docs/deployment/install.md`](./deployment/install.md#work-sources-and-forge-settings-are-records) owns the
step.

### Work-source identity boundary

A hub crossing into work sources keyed by id migrates each source's name to a slug and a display name, and rewrites
every reference to the source, chunks' work refs included, to its id. A work ref naming no source of its tenant is left
as stored and logged, and can never be reattached afterwards; create the missing sources, and carry any
`[[work_source]]` blocks into records, before pulling.
[`docs/deployment/work-sources.md`](./deployment/work-sources.md#upgrading-a-hub-with-existing-external-chunks) owns the
check. A configuration document applied afterwards keys each work source by `slug`; one keyed by `name` alone is refused
`422`.

### Capability-reporting boundary

A runner that reports no capabilities is eligible for nothing. This is breaking on the hub↔runner wire, because the
empty `capabilities` default used to mean "no filter".

**Order.** Upgrade every runner to capability-reporting **before** deploying the hub.

**If a runner is still pre-boundary.** It registers, but the matched peek never returns it an entry and every claim it
makes is refused with a `409` naming it as `incompatible_runner_id`.

**Getting back.** The condition clears the moment that runner is upgraded; there is nothing to repair on the hub.

### Runner identity boundary

One release keys every runner by an id the hub mints, and retires `runner_auth_mode`. From that release on:

- **Every runner authenticates.** A fleet call without a token the hub issued is refused with a `401` under every
  configuration. A `blizzard-hub.toml` that still sets `runner_auth_mode` boots with the key ignored; delete it whenever
  convenient.
- **Ids are hub-minted.** The hub's migration gives every runner an `rn_` id and keeps its old id as its name. Each
  enrolled token resolves to its runner's new id, so no runner re-enrolls. Operator verbs and `/api/runners/{id}` take
  the `rn_` id, which `hub runner list` shows beside each name, so a script that passed an old id passes the new one.
- **A runner that held no token** — one a `warn` hub admitted — keeps its history under its new id, but is refused until
  `blizzard hub runner enroll <id>` mints its token. Put the token `enroll` prints in the runner's runtime-dir `.env`
  under the variable it names.
- **The name is the runner's own.** A pre-host `blizzard-runner.toml` that declares a `runner_id` and no `name` reads
  that value as the name, and [graduation](#host-graduation-boundary) carries it into the host file's `name`; a runner
  renames itself by changing `name` and restarting ([remote-runner.md](./remote-runner.md#point-it-at-the-hub)).
- **`runner init` adds the runner** at the hub its config names and writes its token
  ([runner-auth.md](./deployment/runner-auth.md#adding-a-runner)). Anything that re-runs init on a runner directory that
  outlives its hub's data passes `--allow-readd`.
- **Exported and traced runner ids change.** The egress `steps` and `invocations` rows and the `blizzard.runner.id` span
  attribute carry the `rn_` id from the upgrade on, each with the runner's name beside it.
  [egress.md](./deployment/egress.md#upgrading-to-hub-minted-runner-ids) owns re-exporting history under the new ids,
  and [tracing.md](./deployment/tracing.md#upgrading-to-hub-minted-runner-ids) owns querying across the upgrade.

**Order.** Across this boundary a runner may not run against the hub until it has been upgraded: the hub takes every
runner's identity from its bearer token and answers with `rn_` ids that a runner of the previous release cannot follow.
Let the chunks in flight finish, stop every runner, and take a hub store backup ([`docs/backup.md`](./backup.md)).
Upgrade each runner while it is stopped: its store migration runs offline before the daemon starts, as the packaged
unit's `ExecStartPre` runs it. Upgrade the hub, which migrates on boot. Then start the runners; each registers with the
token it already holds and keeps the id the hub minted for it.

**If a runner is still pre-boundary.** It is not supported against the upgraded hub; keep it stopped until it is
upgraded.

**Getting back.** A rollback across this boundary is lossy for runner ids;
[`docs/rollback.md`](./rollback.md#what-a-rollback-does-not-undo) names what does not come back.

### Tenants boundary

One release holds the hub's fleets as tenants ([tenants.md](./deployment/tenants.md)). From that release on:

- **The store migrates into one tenant.** The hub's migration creates the tenant `default` and carries every existing
  row into it. Each person's role becomes a membership there: `guest`, `contributor` and `admin` keep theirs, the
  claimed superuser becomes an `admin` member and a hub administrator, and a `pending` person gets no membership.
  Sessions survive, so nobody signs in again.
- **Sign-in is invite-only.** Existing people keep their memberships and sign in as before. A person the hub does not
  know needs an invitation, and the configured `[auth].superuser` still signs in uninvited
  ([human-auth.md](./deployment/human-auth.md#who-may-sign-in)). Issue invitations for anyone you expect to join.
- **Roles are managed per tenant.** `blizzard hub member` and `/api/members` manage a tenant's members; `GET /api/users`
  and `POST /api/users/{id}/role` still answer, over the request's tenant's members only.
- **Exports are a hub administrator's.** Egress and trace status, backfill, reset and replay take `export:admin`, which
  no tenant role holds. Egress rows gain `tenant_id` and `tenant_name`
  ([egress.md](./deployment/egress.md#upgrading-to-tenants)).
- **Runners need nothing.** The hub↔runner wire change is additive, so the usual skew window holds: each runner keeps
  its id and token, serves `default`, and learns its tenant from its next registration.

**Order.** Take a hub store backup ([`docs/backup.md`](./backup.md)), then upgrade the hub, which migrates on boot.

**Getting back.** The migration's downgrade refuses while the hub holds more than one tenant, or while a tenant's
deletion is underway, naming them; a rollback is possible only from a hub that holds `default` alone.

### Host graduation boundary

One release makes every runner directory a host directory: it reads `blizzard-host.toml`, keeps its store at
`data/host.db`, and keeps each runner's token under a variable of its own. The release refuses a directory that holds
`blizzard-runner.toml` and no `blizzard-host.toml`. `blizzard runner host`, `migrate` and `init` all refuse it, naming
this page, and change nothing, so a standard upgrade pass that reaches an unconverted directory stops before restarting
anything.

**Order.** Graduate every runner directory on the machine together, in one session, with the release installed and the
runners stopped: runners sharing one installation cannot graduate one at a time, since the release they share refuses
whichever is left.

1. **Rehearse.** Install the new release apart from the one the runners run, in a separate virtualenv, and call that
   venv's `blizzard`. Build the copy from parts, never by copying the directory: a fresh `<copy>/data` and the runner's
   host file and `.env`, leaving behind the live `data/` (its store's `-wal`/`-shm`, which SQLite could replay into the
   copy) and `runner.sock`. Convert the copy's file by step 6, and drop from the copy's host file any `db_url` that
   names the live store, so `data/host.db` applies: a `db_url` kept there makes `migrate --dir <copy>` migrate the live
   store under the running daemon. Then take the store, which is still in use, with SQLite's backup API —
   `sqlite3 -readonly <dir>/data/runner.db ".backup '<copy>/data/runner.db'"` — never a file copy, which can miss pages
   still in the write-ahead log. The copy holds the converted `blizzard-host.toml` and the `.env` with the renamed token
   variable beside the store, since `host --check` reads both. A token held outside `.env` (a unit's `Environment=`, the
   launching shell) must be exported as `BZ_HUB_TOKEN_<NAME>` in the shell that runs the copy's `--check`, or written
   into the copy's `.env`. Run `blizzard runner migrate --dir <copy>` and `blizzard runner host --check --dir <copy>` on
   the copy; the check resolves the token at the live hub, a read that registers nothing and changes nothing. The copy
   is only for `migrate` and `--check`: never run `host` on it, which would register a second host under the live
   runner's id. A failure costs nothing.
2. **Drain.** Pause every runner at the hub (`blizzard hub runner pause <runner_id> --hub-url <hub>`, adding
   `--tenant <tenant_id>` when you belong to several tenants), so nothing new is claimed, and let any chunk already
   claimed reach the end of its current node. Close every open takeover, whose session holds an address the restart
   retires. Work in the middle of a node needs no draining; the restart resumes it.
3. **Stop** every runner.
4. **Install** the new release where the runners run. Do it after the stop and before the migrate: a runner restarted
   under the new release refuses the unconverted directory, so the new release belongs on the machine only once nothing
   is left to restart.
5. **Back up** each directory's `data/runner.db` with its `-wal` and `-shm` siblings, its `blizzard-runner.toml`, and
   its `.env` to a dated directory.
6. **Convert the file.** The runner's directory becomes the host directory, and `blizzard-runner.toml` becomes
   `blizzard-host.toml`:
   - The host keys stay at the top: `hub_url`, `host`, `port`, `public_url`, `trusted_proxies`, `session_secret_env`,
     `[auth]`, `[tracing]`, `[transcripts]` and `[worker_stdout]`.
   - `workspace_*`, `base_branch`, `max_environments` and the workspace prompt keys become one `[[workspace]]`;
     `base_branch` and `max_environments` keep their names there: `workspace_id` is its `id` (`workspace-local` when the
     old file set none), `workspace_root` its `root`, `workspace_provider` its `provider`, `workspace_envs` its `envs`,
     `workspace_prompt` its `prompt`, `workspace_prompt_file` its `prompt_file`, `workspace_prompt_package` its
     `prompt_package`, and each `[[workspace_repo]]` a `[[workspace.repo]]`.
   - Everything else becomes one `[[runner]]`; the keys the host file refuses at the top level for that reason are
     `name`, `projects`, `gates`, `runner_prompt`, `runner_prompt_file`, `transcripts_root`, `harness`, `claude_code`,
     `opencode`, `models`, `effort`, `cost`, `queue`, `context`, `worker`, `harness_binary`, `harness_permission_mode`,
     `worker_settings_path` and `claude_code_credentials_path`. Its `name` is the old `name`, or the legacy `runner_id`
     key, which held a name, or `runner-local` when the file had neither. Its `id` is the hub id the store records as
     its identity, which `blizzard hub runner list` shows beside the name. Read it from the store: first
     `sqlite3 -readonly <dir>/data/runner.db "select distinct runner_id from runner_identity"`; more than one result
     means the store names several runners, so stop and go back by **Getting back**. Then
     `sqlite3 -readonly <dir>/data/runner.db "select runner_id from runner_identity order by id desc limit 1"` prints
     the newest row's id. Step 8's check refuses an `id` other than the one the store names. Its `gates`,
     `runner_prompt`, `runner_prompt_file`, `harness_binary`, `harness_permission_mode`, `[harness]`, `[claude_code]`,
     `[opencode]`, `[models]`, `[effort]`, `[worker]`, `[queue]`, `[context]`, `[cost]`, `transcripts_root`,
     `worker_settings_path` and `claude_code_credentials_path` move under it, each path keeping its value. A moved
     table's header takes the `runner.` prefix: `[opencode]` becomes `[runner.opencode]`, `[opencode.models.aliases]`
     becomes `[runner.opencode.models.aliases]`.
   - Its `projects` are bindings of the form `{ project = "<slug>", workspace = "<workspace id>", agents = <n> }`, one
     per project it served: the old `projects` list, or, where the file had none, each project the hub last answered it
     serves, which the store records in `hub_served_projects`:
     `sqlite3 -readonly <dir>/data/runner.db "select
     position, entry, slug, project_id from hub_served_projects order by position"`
     lists them, and each row's `slug` becomes a binding's `project`. A row with a NULL `slug` is an entry no project
     answered to: use its `project_id` when it has one, and otherwise drop it, since a binding naming no project is
     refused. **Split the old `max_agents` across the bindings, at least 1 agent each.** Each binding's `agents` caps
     that binding alone, so an old cap below the number of served projects graduates higher than it was, unless you drop
     projects.
   - Its `subscription` names its one `[[subscription]]` declaration. A file with several declarations moves every one
     to the host and names the plan its enabled harness spends. A file with none sampled a plan synthesized from
     `[external_subscription_usage]`; declare it as `[[subscription]]` with `slug = "anthropic"`, `name = "Anthropic"`,
     `provider = "anthropic"` and the old table's `sample_interval_seconds` and `credentials_path`, if it set them, and
     name it. A declaration without `slug`, `name` or `provider` is refused.
   - `db_url` is optional at the host level, and defaults to `data/host.db`. Drop a `db_url` that names the
     `data/runner.db` of the directory the file sits in, whether by a relative or an absolute path, so the default
     applies; this holds for the live directory and for a copy alike. Keep a `db_url` only for a store elsewhere on
     purpose.
   - `token_env` is dropped; the host file refuses it, as it refuses `runner_id`, `workspace_*`, `max_agents` and
     `[external_subscription_usage]`, naming where each belongs.
   - Rename the token variable `BZ_HUB_TOKEN` (or the one `token_env` named) to `BZ_HUB_TOKEN_<NAME>`, where `<NAME>` is
     the runner's name upper-cased with every character outside `A-Z0-9` replaced by `_`: `r-claude` reads
     `BZ_HUB_TOKEN_R_CLAUDE`. Rename it wherever the old one was set: `.env`, a unit's `Environment=` or
     `EnvironmentFile`, or the shell that launches the runner. A token may instead sit in the host file's `[hub_tokens]`
     table, keyed by the runner's name.
   - Place the tables in order: top-level keys first; each `[runner.*]` table after its `[[runner]]` and before the next
     `[[...]]`; each `[[workspace.repo]]` after its `[[workspace]]`. TOML assigns a key to the nearest table header
     above it, so a key placed after a header belongs to that table.
   - Rename the old file to `blizzard-runner.toml.graduated`.
7. **Migrate the store.** `blizzard runner migrate --dir <dir>` folds `data/runner.db`'s write-ahead log into it and
   moves it, with its siblings, to `data/host.db`, then applies the pending revisions. It adopts only when the host file
   configures no other store, no `data/host.db` exists, and no pre-host daemon answers on the directory's `runner.sock`;
   it holds the directory's lock for the move. A host store that already exists is migrated in place. Run `migrate`
   first: every other verb refuses a directory whose pre-host store is not yet adopted, naming `migrate`, and creates no
   `data/host.db`. An empty `data/host.db` beside `data/runner.db` is refused by `migrate`; remove the empty file and
   re-run. A `data/host.db` that holds tables beside it is refused too: decide which file is the runner's store and move
   the other aside by hand, since `migrate` will not choose.
8. **Check.** `blizzard runner host --check --dir <dir>` loads the host file, verifies the store's revision, and
   resolves each runner's token to its `id` at the hub, starting nothing. It must pass before anything starts. A refusal
   that the store belongs to another runner than the configured one means the `[[runner]] id` is wrong: it prints the id
   to correct it to, which is the one step 6 reads from the store; when it lists more than one runner, go back by
   **Getting back** whatever id it prints. A store that names several runners, the configured one among them, is refused
   untouched with the instruction to stop and restore the right store: a host store holds one, so go back by **Getting
   back** rather than force the check. The check does not cover prompt files, prompt packages or the harness config
   bundle: they resolve only at start, so a missing one first shows there (step 9). During graduation never run
   `blizzard runner store reset`, which sets the store aside and starts the runner on an empty one, abandoning its
   leases and backlog.
9. **Start** each host with `blizzard runner host --dir <dir>` (or the packaged unit that runs it), confirm
   `blizzard runner status --dir <dir>` names each runner and its hub id, and resume each runner at the hub
   (`blizzard hub runner resume <runner_id> --hub-url <hub>`, adding `--tenant <tenant_id>` when you belong to several
   tenants). A `warning: runner <name> (<id>) is halted: …` line at start means that runner did not start: stop the host
   and return to step 8. A host that exits at start with a config error names the key or file it could not resolve, a
   prompt file, a prompt package or the harness config bundle among them: fix that key in `blizzard-host.toml`, or go
   back by **Getting back**.

The result is an unregistered host of one runner, under the same id and token, with every chunk it held.

To gather several graduated hosts into one registered host, take each runner under it at the hub, then move it in with
`blizzard runner ingest` ([runner-auth.md](./deployment/runner-auth.md#ingesting-a-runner-from-another-store)).

**One directory per store.** `data/host.lock` and `host.sock` guard the host directory, not a store named by `db_url`;
`runner.sock` is only probed for a pre-host daemon left running, in the host directory and beside a configured store
that sits in another directory's `data`, where `migrate` and `host --check` refuse while one answers. A configured store
belongs to exactly one host directory; never point two at it.

**Getting back.** Stop the hosts, restore the backed-up files over the converted ones, remove `blizzard-host.toml` and
`data/host.db*`, reinstall the previous release, start the runners and resume them. Token renames made outside `.env` (a
unit's `Environment=` or `EnvironmentFile`, the launching shell) are not in the backup: back them up before the
conversion, or rename them back to the variable the previous release reads. The hub needs nothing undone, and this is
clean only before the runners resume work: after that, the hub has taken in leases, results and facts the restored store
never saw, so the store is older than the hub's view of the runner. Resume a runner on a restored store only when it has
done no work since the conversion; past that, its restored store cannot be trusted to match the hub, and the runner
should be re-added instead (`blizzard runner init --allow-readd`).

## Pull and recreate

From `packaging/docker/`, pull the tag:

```bash
docker pull ghcr.io/c5xlabs/winter-fleet-hub:0.7.1
```

Set `WH_IMAGE` to that tag in `.env`. Releases after 0.7.0 publish only `ghcr.io/c5xlabs/winter-fleet-hub`, so a `.env`
that still names `ghcr.io/paul-gross/blizzard-hub`, `latest` included, stays on 0.7.0 until its image name changes. Then
check the deployment's variables and recreate the hub alone, leaving postgres and Caddy untouched:

```bash
./preflight.sh && docker compose up -d hub
```

`WH_IMAGE`, `WH_SITE_ADDRESS`, `WH_HTTP_PORT` and `WH_HTTPS_PORT` replace `BLIZZARD_HUB_IMAGE`, `BLIZZARD_SITE_ADDRESS`,
`BLIZZARD_HTTP_PORT` and `BLIZZARD_HTTPS_PORT`, and the hub container's `WH_*` variables replace its `BZ_HUB_*` ones.
The old names stay accepted until their removal, so an `.env` that still sets them keeps working; rename each in place
rather than adding the new name beside it. `preflight.sh` refuses a pair set to two different values, naming both and
where each is set, before any container starts.

The shipped compose file mounts `winter-hub.toml`, replacing `blizzard-hub.toml`; carry your edits of the old file into
the new one, then delete the old one, before recreating. The entrypoint removes the empty `blizzard-hub.toml`
placeholder the old mount left in the volume. A volume holding a real `blizzard-hub.toml` that differs from the mounted
`winter-hub.toml` makes the hub refuse to start until one of them is removed.

Recreation is what migrates: the entrypoint migrates the store to the new head before serving, and the daemon refuses to
start on a revision mismatch.

Confirm the new version is serving:

```bash
curl -s https://<your-domain>/api/health | jq .version
curl -s https://<your-domain>/api/ready
```

A failed migration exits the container with the reason in `docker compose logs hub`, leaving the store unchanged because
migrations run in a transaction; the previous tag stays pullable ([`docs/rollback.md`](./rollback.md)).

## Why the restart is safe while runners are mid-work

A runner reaches the hub outbound-only and never assumes it is reachable — that is what makes the restart safe.

A runner's usage, event, and completion traffic is store-and-forward: it keeps working and buffers while the hub is
down, then flushes once the hub answers, losing nothing and double-sending nothing because replay is idempotent. The
intentional exception is a pre-boundary slug-less subscription sample, which the hub rejects rather than stores — the
runner acks it and moves on instead of wedging the queue, so the rest of the buffer still flushes. Upgrade runners
before the hub; see the subscription-usage response boundary above.

A chunk a runner is mid-node on stays claimed across the outage, and the runner's recovery pass — the same one that
survives a `kill -9` ([`docs/deployment.md`](./deployment.md#the-colocated-topology)) — re-reads state when the hub
returns instead of assuming the work was lost.

A worker's hub-proxied read — the runner-local routes that forward to the hub on a worker's behalf — rides the restart
out too: the forward retries with bounded backoff instead of surfacing the restart window's `502` straight to the
worker, so a call landing mid-swap still answers once the hub comes back.
