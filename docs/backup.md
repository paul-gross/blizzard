# Backup

This is the durable-state inventory for the compose deployment ([`docs/install.md`](./install.md)) and its single owner
— when a durable path moves, update it here first. [`packaging/docker/README.md`](../packaging/docker/README.md) carries
only the one-mount summary.

[`packaging/docker/compose.yaml`](../packaging/docker/compose.yaml) pins the compose project name (`name: blizzard`), so
the volumes resolve to fixed names — `blizzard_hub-data`, `blizzard_postgres-data`, `blizzard_caddy-data`,
`blizzard_caddy-config`. `-p`/`COMPOSE_PROJECT_NAME` overrides the pin; confirm with `docker volume ls` or
`docker compose -f packaging/docker/compose.yaml config --volumes`.

## What is durable

**The store** is the only irreplaceable state — every chunk, fact, question, graph, and stored transcript segment the
board reads; always back it up. It is the whole `postgres-data` volume by default, or `data/hub.db` together with its
`data/hub.db-wal` sidecar (when one exists) on the `hub-data` volume if the compose hub is configured to use sqlite.

**Signing keys.** `data/auth/signing-keys/` on the `hub-data` volume holds the IdP RSA keypair(s) plus `meta.json`
(`src/winter_fleet/hub/auth/signing.py`), populated only once `auth.mode = "oauth"` is configured — back it up from then
on. Losing the signing keys invalidates every live session and forces a fleet-wide re-login: a runner's JWKS cache
re-fetches on an unknown `kid`, but the key itself never comes back.

**Secret keys.** `data/auth/secret-keys/` on the `hub-data` volume holds the key that seals every stored secret, plus
`meta.json` ([`docs/deployment/secrets.md`](./deployment/secrets.md)). Back it up together with the store: the stored
ciphertext is useless without it, and a lost key means every secret must be set again. It is absent when
`BZ_HUB_SECRET_KEY` supplies the key, which then belongs in your own secret management.

**Fixture ledger.** Optional fixture tooling owns `fixtures/ledger.db` under `$BZ_HUB_RUNTIME`; the hub daemon does not
create or open it. Back it up with the hub state when fixture tooling is in use. Stop fixture operations before copying
it, so the database and any SQLite sidecars are captured consistently.

[`contracts/config/hub.json`](../contracts/config/README.md) lists these paths beside the config keys the hub reads; the
merge gate fails when one moves without the document.

Signing keys and secret keys live on the `blizzard_hub-data` volume regardless of which store backend runs.

**Caddy state.** The `caddy-data` and `caddy-config` volumes hold the minted TLS certificate and Caddy's own state;
backing them up is optional — losing them costs one re-issuance from Let's Encrypt on next boot, not data.

**Configuration.** The compose deployment bind-mounts `blizzard-hub.toml` from `packaging/docker/blizzard-hub.toml` —
git-tracked source, already versioned. The colocated wheel/systemd deployment instead writes it into the runtime dir,
where it does need backing up.

## The postgres store

The postgres store snapshots live, no stop required — postgres's MVCC yields a consistent dump while the hub keeps
running. Run the dump inside the postgres container via `sh -c` so `$POSTGRES_USER`/`$POSTGRES_DB` resolve from the
container's own environment (compose injects them from `.env`) — they are not set in your shell.

Snapshot, from `packaging/docker`:

```bash
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > hub-postgres-backup.dump
```

Restore into a fresh or emptied database, from `packaging/docker`:

```bash
docker compose stop hub
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < hub-postgres-backup.dump
docker compose up -d hub
```

## The hub-data volume

Stop the hub and any fixture operations before tarring the `hub-data` volume — a live write mid-tar is not a safe copy.
With the store on sqlite (`data/hub.db` on this same volume), the whole-volume tar already carries the store too — stop
the hub first as always. The reference compose file sets `BZ_HUB_DB_URL` to postgres explicitly; using sqlite requires
changing that hub environment configuration, not merely unsetting the variable in your shell.

Snapshot:

```bash
docker compose stop hub
docker run --rm -v blizzard_hub-data:/from -v "$(pwd)":/to alpine tar czf /to/hub-data-backup.tgz -C /from .
docker compose start hub
```

To snapshot only the signing and secret keys, skipping the reclaimable workdirs — with the hub stopped, as for any
hub-data tar:

```bash
docker run --rm -v blizzard_hub-data:/from -v "$(pwd)":/to alpine tar czf /to/keys-backup.tgz -C /from data/auth
```

Restore into a fresh volume. The hub container is removed first, not merely stopped — Docker refuses to remove a volume
any container still references, stopped ones included — and the closing `up -d` recreates it:

```bash
docker compose rm -sf hub
docker volume rm blizzard_hub-data   # destructive — only once you're sure
docker volume create blizzard_hub-data
docker run --rm -v blizzard_hub-data:/to -v "$(pwd)":/from alpine tar xzf /from/hub-data-backup.tgz -C /to
docker compose up -d hub
```

## The runner host

A runner host's durable state is its directory: the host file `blizzard-host.toml`, `.env`, and `data/`, which holds the
store `host.db` and `data/secret-keys/`, the host's key. Back the key up together with the store: each runner's hub
token is sealed under it, and a lost key leaves every runner refusing until its token is set again
([`docs/deployment/runner-auth.md`](./deployment/runner-auth.md#the-hosts-key)). It is absent when `BZ_HOST_SECRET_KEY`
supplies the key, which then belongs in your own secret management. Stop the host before copying the store.

The store also holds which runners are the host's — each runner added, through the API, the CLI or the host file, and
each retired — so a host file restored without its store does not say which runners the host serves. Back up the store
and the host file together. `runner ingest` copies the path files a moved runner's `[[runner]]` reads under
`ingested/<runner-id>/` in the host directory, so back that up with the directory while a `[[runner]]` points into it,
as you would an older host's `runners/<name>/`.
