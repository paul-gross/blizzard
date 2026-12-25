# Install

This is the quickstart for running blizzard from the published container image via `docker compose` — the hub, postgres,
and a Caddy front terminating TLS. The one prerequisite is Docker with the `compose` plugin.

The stack is three services — postgres, hub, and caddy — with the hub gated on postgres reporting healthy, so it never
runs its migrations against a database that is not up. It ships the hub only; an operator who wants the runner on the
same machine takes the colocated wheel + systemd path in [`docs/deployment.md`](./deployment.md) instead.

## Configure

Configuration starts from the shipped example, and the `cd` below establishes the directory every remaining command in
this quickstart runs from:

```bash
cd packaging/docker && cp .env.example .env
```

`POSTGRES_PASSWORD` must be changed before any use beyond local evaluation.

`WH_SITE_ADDRESS` decides the serving mode. A DNS name already pointed at this host — say `blizzard.example.com` — gets
real TLS that Caddy mints and renews unprompted. The default `:80` gets a localhost evaluation profile over plain HTTP,
with no domain needed.

`.env.example`'s own inline comments are the per-key reference for every variable, including the `WH_IMAGE` override
that points the deployment at a locally built image instead of the published GHCR tag. The image's full mount and
environment-variable reference lives in [`packaging/docker/README.md`](../packaging/docker/README.md).

`WH_IMAGE`, `WH_SITE_ADDRESS`, `WH_HTTP_PORT` and `WH_HTTPS_PORT` replace `BLIZZARD_HUB_IMAGE`, `BLIZZARD_SITE_ADDRESS`,
`BLIZZARD_HTTP_PORT` and `BLIZZARD_HTTPS_PORT`. The old names stay accepted until their removal; both names set to the
same value is accepted, and to different values is refused. Set only one name per setting: `./preflight.sh`, run before
every `docker compose up`, refuses a pair set to two different values in the shell or `.env`.

`winter-hub.toml` is bind-mounted read-only from `packaging/docker/` and is declarative rather than scaffolded. Its
`trusted_proxies` names this compose network's subnet, which is what makes Caddy's forwarded headers trusted. On first
start, explicitly stated live settings seed the store; subsequent edits do not override stored live entries. Boot
settings remain in the file and take effect on restart. See [hub settings](./deployment/hub-settings.md) for live
changes and [upgrade](./upgrade.md#hub-settings-boundary) for seeding and rollback.

## Pin and verify the image

Every release publishes `blizzard-hub-<version>-image.txt`, one line naming the image by digest. Set `WH_IMAGE` in
`.env` to that digest — the pin that cannot move:

```bash
WH_IMAGE=ghcr.io/c5xlabs/winter-fleet-hub@sha256:<digest>
```

An exact version tag, `ghcr.io/c5xlabs/winter-fleet-hub:<version>`, is the readable pin; `latest` is neither — it
follows each stable release, and is the evaluation default `.env.example` ships. Before running the image, verify its
signature against the release identity:

```bash
cosign verify ghcr.io/c5xlabs/winter-fleet-hub@sha256:<digest> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github\.com/c5xlabs/winter-fleet/\.github/workflows/release\.yml@refs/tags/v'
```

[`docs/verifying.md`](./verifying.md) owns the rest of the checks.

## Bring it up

```bash
./preflight.sh && docker compose up -d
```

`preflight.sh` exits non-zero, naming the two variables and where each is set, when a Winter name and the deprecated
name it replaces disagree; pass it the same `--env-file` you pass Compose.

The hub container publishes no host port and is reachable only through Caddy, so everything is checked at the site
address. `/` serves the board, and `/api/ready` reports `"ready":true` — on the evaluation profile,
`curl http://localhost/api/ready`. It and `/api/health` are the endpoints to script liveness and readiness against.

## Durable state

Every path that has to survive a restart lives on a named docker volume, so `docker compose down` without `-v` followed
by `up` loses nothing. [`docs/backup.md`](./backup.md) owns the inventory of which state is durable, which is
reclaimable, and how each is snapshotted and restored.

## Adding a runner

Adding a runner against this hub, from any machine, is [`docs/remote-runner.md`](./remote-runner.md).

## Installing a Fleet client

The product once called Blizzard is Winter Fleet. Two clients replace the commands that talk to a running hub or runner,
and `winter-fleet` runs the services themselves:

| Was                       | Now             | What changed                                                                                   |
| ------------------------- | --------------- | ---------------------------------------------------------------------------------------------- |
| Blizzard                  | Winter Fleet    | The product's name. Projects, saved work and installations named Blizzard keep their name      |
| `blizzard hub`            | `winter hub`    | The same commands and options, from the Hub client                                             |
| `blizzard runner`         | `winter runner` | The same commands and options, from the Runner client                                          |
| Other `blizzard` commands | `winter-fleet`  | The same commands and options: `init`, `migrate`, `host` and the rest that act on this machine |

The old names still work and name their replacement on stderr; they are deprecated, to be removed in 0.9, and so are
`blizzard-hub` and `blizzard-runner`. `winter-fleet` has whatever acts on the machine's own installation, so it must run
there: setting up, migrating, starting or repairing a hub or a runner host. It also has the commands that work on a
stopped runner host, which `winter runner` cannot reach: `add`, `retire`, `tick`, `token set`, `prompt install`,
`prompt clear`, `workspace …` and `subscription …`. Each client explains its own commands offline with
`winter hub context` and `winter runner context`.

A release comes in one of two shapes, decided by its tagged tree. A tree without a root `fleet-cli-release.toml` ships
the services alone; build `winter hub` and `winter runner` from that checkout as
[`docs/ci.md`](./ci.md#rust-fleet-cli-acceptance) describes. A tree with that marker also attaches both Rust clients as
one archive per role and target, Linux and macOS on x86_64 and ARM64; [`docs/verifying.md`](./verifying.md) owns the
inventory and its target names. `master` carries the marker from the change that publishes the clients onwards, so every
tag cut from it is marked ([`docs/ci.md`](./ci.md#releasing-the-native-clients)). Install only the role a machine needs:
the Hub client on an operator's laptop, the Runner client on a worker host. Neither needs Python, a checkout or the
other role.

A client is installed by the Winter launcher, `winter`, from `c5xlabs/winter`. The marker names the exact launcher
version every release check used, its tag commit and the SHA-256 of each target's `winter-<target>.tar.xz`; download
that launcher archive from that release and check it against the marker's `[sha256]` entry for that target before
extracting it.

Select the client version in the workspace's `.winterrc`, using the release version without its `v`:

```toml
[versions]
hub = "0.7.1"
runner = "0.7.1"
```

Then install that version. Keep only the lines for the roles this machine needs, here and above:

```bash
winter install hub 0.7.1
winter install runner 0.7.1
```

Each prints `<role> <version> fetched` and stores the client under `$XDG_CACHE_HOME/winter/versions/<role>/<version>/`,
or `~/.cache/winter/versions/` when that variable is unset. Switching versions is a `.winterrc` edit and another
install; the services need no redeploy. To try a client without touching your own configuration and cache, give the
install a fresh `HOME`, `XDG_CONFIG_HOME` and `XDG_CACHE_HOME`, as the release's own install proof does.

### Running the Hub client from anywhere

As the account that runs it, put `hub = "0.7.1"` under `[versions]` in a `.winterrc` in its home, which covers every
directory below it, then:

```bash
winter install hub 0.7.1
winter hub --version
```

### Giving workers the Runner client

Every worker runs plain `winter runner`, for its heartbeats, questions and artifacts, whatever provider its workspace
uses. A worker's environment carries no `XDG_CACHE_HOME`, so install the client with that variable unset, which puts it
in the account's default cache. On each worker host, as the account the runner service runs as:

1. Put the launcher on the service's `PATH`.
2. Select the version, the one the hub runs or is about to run, where every workspace root finds it: the launcher takes
   each role from the nearest `.winterrc` at or above the directory a command runs in that sets it, and every file on
   that path must be valid. One in the account's home covers the workspaces below it.

   ```toml
   [versions]
   runner = "0.7.1"
   ```

3. Fetch the client:

   ```bash
   winter install runner 0.7.1
   ```

4. Check it from each workspace root with only what a worker has, giving `PATH` the service's own value:

   ```bash
   env -i HOME="$HOME" PATH="$PATH" winter runner --version
   ```

A pull request's native package run is **staged proof** only: its archives live in that run's workflow artifacts and are
installed from a loopback server. A client is **publicly available** only once a marked tag's release is published, its
`verify` job is green and all four native install jobs installed each role from the release page.
[`docs/ci.md`](./ci.md#releasing-the-native-clients) owns those jobs and what an operator does when one fails.
