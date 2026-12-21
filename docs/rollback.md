# Rollback

Rolling back the compose deployment ([`docs/install.md`](./install.md)) is two moves: reverse the store to the older
tag's schema revision with `migrate --down`, then put the older image tag back. The order is fixed — stop the hub,
downgrade on the new image, swap the tag, then start the hub again.

The guarantee this rests on — that every schema revision blizzard ships keeps a working downgrade — is owned by
[`docs/versioning.md`](./versioning.md).

Rehearse this end to end against a real compose stack before you need it.

## 1. Stop the hub

From `packaging/docker/`:

```bash
docker compose stop hub
```

Postgres and Caddy keep running. Migrations run offline, and nothing should be writing to the store mid-downgrade.

## 2. Read the revision the older tag expects

The revision the target tag expects at its head comes straight out of that image's packaged migration tree, touching no
store:

```bash
OLDER_REVISION=$(docker run --rm --entrypoint blizzard-hub ghcr.io/paul-gross/blizzard-hub:0.2.0 migrate --head)
printf '%s\n' "$OLDER_REVISION"
```

It prints a revision id such as `20260713_1218_hub_walking_skeleton`. An image from 0.7.0 on takes
`--entrypoint winter-fleet` and `hub migrate --head`.

For a runner host rollback, read the older wheel's runner-store head without opening its directory or store:

```bash
older/bin/blizzard-runner migrate --head
```

Here `older` is a separate virtualenv with the older wheel installed; the runner migration tree is independent of the
hub's. A wheel before 0.7.0 keeps the old command names, which is why this step reads `blizzard-runner`; a wheel from
0.7.0 on has it as `winter-fleet runner migrate --head`. Downgrade the store from the venv being rolled back from, with
`winter-fleet runner migrate --dir <host-directory> --down <revision>`, then swap the venv's package as
[`upgrade.md`](./upgrade.md#the-package-and-its-command-are-named-winter-fleet) describes for going back.

An older wheel loads a host file that carries `[runner.throttle]` and ignores it, so the runner would run unthrottled;
remove the table before installing the older wheel.

## 3. Downgrade, on the new image

Reverse the store to that revision:

```bash
docker compose run --rm hub winter-fleet hub migrate --dir /var/lib/blizzard/hub --down "$OLDER_REVISION"
```

The downgrade must be run using the **new** image — the one being rolled back from — because a revision's `downgrade()`
code ships in whichever image build introduced that revision.

An explicit command passed to `docker compose run` bypasses the entrypoint's init-migrate-serve boot and execs that
command instead, which is what runs the downgrade without booting the daemon.

## 4. Put the older tag back

Set the image variable `.env` already uses, `WH_IMAGE` or the deprecated `BLIZZARD_HUB_IMAGE`, to
`ghcr.io/paul-gross/blizzard-hub:0.2.0` — the same target tag queried in step 2 — then bring the hub up:

```bash
./preflight.sh && docker compose up -d hub
```

Going back across 0.7.0, where the settings and files took Winter names, also needs the older release's `compose.yaml`
and the old names back: [`upgrade.md`](./upgrade.md#settings-and-files-take-winter-names) says what an older release
cannot read.

On the way back up the old image's own entrypoint migration is a no-op — the store already sits at exactly its head.

## 5. Confirm

```bash
curl -s https://<your-domain>/api/health | jq .version
curl -s https://<your-domain>/api/ready
```

The first reports the older version, the second `"ready":true`.

## What a rollback does not undo

A downgrade reverses schema shape, not meaning: data written under the newer schema that the older code has no column
for does not come back.

It also leaves everything outside the store untouched, such as the signing keys, so a rollback is not a restore. If a
bad release also corrupted state outside the store, restore from backup ([`docs/backup.md`](./backup.md)).

A rollback past the `chunk_deleted` migration resurrects every chunk deleted after it into the claimable queue — its
`hub:` items stay withdrawn, so a runner picking it back up runs against dead pointers.

A rollback past the `shell_start_ticks_bigint` migration is refused, changing nothing, on a runner store that recorded a
shell check while its host had been up for more than about 249 days: the older schema cannot hold that start time.
Rebooting does not clear it. Go back by restoring the store's backup from before the upgrade
([`docs/backup.md`](./backup.md#the-runner-host)).

A rollback past the `runner_minted_ids` migration keys every runner by its current name again, so a rename made since
carries over, and a runner whose name another runner shares as a name or an id keeps its `rn_` id. A runner named `hub`
is keyed `hub` again — the hub's own executor id — so its lease and transition rows can no longer be told apart from the
hub node's. A runner added but never connected comes back as registered when it was added, and who added each runner is
lost. Each runner rolls back with its hub: its own store's downgrade keys its rows by the name of its latest
registration, or by `runner-local` if it never registered, so roll a runner back only after it has registered with the
upgraded hub. A rolled-back runner whose older config names a different id reads its local pause facts as never set. An
older hub also refuses to export into the widened egress `_schema/` documents until they are moved aside
([`docs/deployment/egress.md`](./deployment/egress.md#upgrading-to-hub-minted-runner-ids)).

A rollback past the `app_credentials` migration is refused while any credential bound to `github.app-installation`
exists, and the refusal names each one. No hub command deletes a credential: with the hub stopped, remove each named
credential by the direct store edit the refusal spells out, then roll back again.

A rollback past the tenants migrations is refused while the hub holds more than one tenant, or while a tenant's deletion
is underway, and the refusal names them: only a hub that holds `default` alone rolls back past them
([`docs/upgrade.md`](./upgrade.md#tenants-boundary)).

A runner store rolled back past the `runner_hub_tokens` migration drops every sealed runner hub token. The older host
reads each runner's token from its `.env` again, which still holds the token from before the upgrade, but not one set
with `winter runner token set` or moved in by `winter-fleet runner ingest` since: put that one in `.env` as
`BZ_HUB_TOKEN_<NAME>` first ([`docs/upgrade.md`](./upgrade.md#runner-hub-tokens-move-into-the-host-store)).

A runner store rolled back past the `hosted_runners` migration drops the record of which runners are the host's. The
older host reads its runners from the host file alone, so each runner added through `winter runner add` or
`POST /api/host/runners` since the upgrade is stranded: it has no `[[runner]]` and no token in `.env`. Retire it at the
hub with `winter hub runner retire <id>` and add it again, or write its `[[runner]]` and `BZ_HUB_TOKEN_<NAME>` back
first ([`docs/upgrade.md`](./upgrade.md#runners-become-records-in-the-host-store)). A runner retired since stays retired
at the hub; drop its `[[runner]]` if the file still holds it.
