# The blizzard hub container image

`Dockerfile` builds the hub — the fleet's HTTP API, SSE stream, and embedded mission-control board — from the release
wheel (`mise run build`), which already embeds both Angular frontends and both migration trees. The image carries no
Node.

For the full install/upgrade/rollback/backup story see `docs/install.md` and `docs/deployment.md` (env-var override
precedence). This file documents the image itself.

## Building

```bash
mise run build          # populates dist/winter_fleet-*.whl
WHEEL="$(ls dist/winter_fleet-*.whl)"; VERSION="$(basename "$WHEEL" | cut -d- -f2)"
./scripts/export-requirements.sh "$VERSION" "$WHEEL" --extra postgres --no-project \
  > "dist/winter-fleet-$VERSION-requirements-pg.txt"   # the locked set the image installs
docker build -f packaging/docker/Dockerfile -t blizzard-hub:local .
```

## Running

```bash
docker run -d --name blizzard-hub \
  -p 8421:8421 \
  -v blizzard-hub-data:/var/lib/blizzard/hub \
  blizzard-hub:local
```

The entrypoint (`entrypoint.sh`) runs three ordered steps — scaffold the config if the volume is fresh, migrate the
store to head, then `exec` the daemon (`bzh:manual-migrations`): the daemon's own startup path never migrates, so a
wheel/image upgrade + restart self-heals exactly like the colocated systemd deployment (`packaging/systemd/`).

## The one mount

Everything durable lives under a single documented path: **`/var/lib/blizzard/hub`**.

| Under the mount           | What it holds                                                                                                                                                           |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `winter-hub.toml`         | The scaffolded config file — bind-mount a pre-authored one read-only for a declarative deployment (e.g. to set `trusted_proxies`, see `packaging/docker/compose.yaml`). |
| `data/hub.db`             | The sqlite store (when `db_url` is left at its default — see below).                                                                                                    |
| `data/auth/signing-keys/` | OAuth login signing keys, only written when `auth.mode = "oauth"`.                                                                                                      |
| `data/auth/secret-keys/`  | The key sealing the hub's stored secrets — back it up with the store (`docs/backup.md`).                                                                                |

A volume scaffolded by an earlier release holds `blizzard-hub.toml` instead; the entrypoint scaffolds only when neither
name is present, and the hub reads whichever one exists. With both present they must be identical, or the hub refuses to
start. The one exception is the empty placeholder a file bind mount leaves behind: when either name holds a config and
the other is zero bytes, the entrypoint deletes the empty one, and leaves it in place when it cannot be removed.

## Environment variables

The container image is configured by its runtime environment — see `docs/deployment/install.md`'s "Overriding config
values from the environment" for the full precedence rule (CLI flag > environment > toml > default). Each variable has a
Winter name and the deprecated Blizzard name in brackets, which stays accepted until its removal. Set one name per
setting: with both set to different values the hub refuses to start, naming the two. An image default applies only when
neither name is set.

| Variable                              | Image default                                         | Purpose                                                                                                                        |
| ------------------------------------- | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `WH_DIR` (`BZ_HUB_DIR`)               | `/var/lib/blizzard/hub`                               | The runtime root the entrypoint scaffolds/migrates/serves.                                                                     |
| `WH_HOST` (`BZ_HUB_HOST`)             | `0.0.0.0`                                             | Bind host — the image default, so the daemon is reachable from outside the container without extra config.                     |
| `WH_PORT` (`BZ_HUB_PORT`)             | *(unset — toml/built-in default, 8421)*               | Bind port. The healthcheck probes the same pair: `WH_PORT`, then `BZ_HUB_PORT`, then 8421.                                     |
| `WH_DB_URL` (`BZ_HUB_DB_URL`)         | *(unset — sqlite under `data/`)*                      | Point at a postgres URL (see the `postgres` extra below) to run the store off-volume.                                          |
| `WH_LOG_FORMAT` (`BZ_LOG_FORMAT`)     | `json`                                                | Structured JSON logs, the shape a container log collector expects.                                                             |
| `WH_SECRET_KEY` (`BZ_HUB_SECRET_KEY`) | *(unset — a key file under `data/auth/secret-keys/`)* | The hub's secret-sealing key, base64 of 32 bytes; `WH_SECRET_KEY_PREVIOUS` also stays readable — `docs/deployment/secrets.md`. |

The hub refuses to start while `WH_FORGE_URL`, `WH_FORGE_TOKEN`, `WH_FORGE_OWNER` or `WH_FORGE_BASE_BRANCH` (or their
`BZ_FORGE_*` predecessors) is set — forge settings are repository records; `docs/deployment/install.md`'s "Work sources
and forge settings are records" owns the upgrade step.

## The `postgres` extra

`pyproject.toml` declares `psycopg[binary]` as an optional `postgres` extra rather than a core dependency, so the
sqlite/systemd deployment stays lean. The image installs `winter-fleet[postgres]`, so pointing `WH_DB_URL` at a postgres
URL (`bzh:sql-portable` — the store URL is the only portability knob, no code branches on the backend) needs no image
change — see `packaging/docker/compose.yaml` for a worked example.

## Health

`HEALTHCHECK` polls `GET /api/health` (a dependency-free liveness signal) with the stdlib `urllib` — no curl in the
image. `GET /api/ready` is the deeper readiness signal (store reachable and at the expected schema revision);
`docker compose`'s health-gated `depends_on` (`compose.yaml`) waits on the container healthcheck, which only reflects
liveness — `blizzard:compose-smoke` is what actually asserts readiness before serving.
