"""SQLAlchemy adapter for the host-registry seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only, status derived
(``bzh:facts-not-status``): retirement derives from the newest row of ``host_lifecycle_facts``; ``name``,
``last_seen_at`` and ``token_hash`` are the refreshed-in-place columns. A host's lifecycle version is its newest
lifecycle fact's id, and every write that moves a runner onto or off a host, or retires it, lands only on the versions
it was decided on."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, CursorResult, Row, func

from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.marks import Mark
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.runners.host import (
    Host,
    HostAddition,
    HostLifecycleFact,
    HostNameTaken,
    HostOrderUnavailable,
    HostReport,
    HostTokenRotation,
    HostUsage,
    HostWorkspace,
    IWriteHostRegistry,
    RunnerAlreadyHosted,
    RunnerNotUnderHost,
    origins_of,
)
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.registration import DeclaredSubscription
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.high_water import advance_high_water
from winter_fleet.hub.store.internal.host_order import HOST_ORDER
from winter_fleet.hub.store.internal.host_usage import read_host_usage
from winter_fleet.hub.store.internal.lifecycle_versions import require_host_lifecycle, require_runner_lifecycles
from winter_fleet.hub.store.internal.mark_columns import mark_columns
from winter_fleet.hub.store.internal.newest_fact import newest_fact_select, newest_retired_select
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in

#: ``(retired, retired_at, retired_by, lifecycle_version)`` off a host's newest lifecycle fact.
_Lifecycle = tuple[bool, datetime | None, str | None, int]


def _locked_token_hash(conn: Connection, host_id: str) -> str | None:
    """The host's current token hash, read under its row's write lock — a no-op ``UPDATE`` as the transaction's first
    statement, then the read (``bzh:store-exclusive-write``; ``FOR UPDATE`` renders nothing on SQLite)."""
    stmts = statements_of(conn)
    hosts = s.hosts
    conn.execute(stmts.update(hosts).where(hosts.c.host_id == host_id).values(host_id=hosts.c.host_id))
    return conn.execute(stmts.select(hosts, hosts.c.token_hash).where(hosts.c.host_id == host_id)).scalar_one_or_none()


class HostRegistryStore:
    """Read-write host-registry adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def get_host(self, host_id: str, *, transaction: Transaction | None = None) -> Host | None:
        with connection_in(self._store, transaction, "get_host") as conn:
            row = conn.execute(self._store.select(s.hosts).where(s.hosts.c.host_id == host_id)).one_or_none()
            if row is None:
                return None
            return self._host(row, self._lifecycle_many(conn, [host_id])[host_id])

    def get_hosts(self, host_ids: Iterable[str]) -> dict[str, Host]:
        ids = list(dict.fromkeys(host_ids))
        if not ids:
            return {}
        hosts = s.hosts
        with self._store.read("get_hosts") as conn:
            rows = [
                row
                for batch in id_batches(ids)
                for row in conn.execute(self._store.select(hosts).where(hosts.c.host_id.in_(batch)))
            ]
            lifecycle = self._lifecycle_many(conn, [row.host_id for row in rows])
            return {row.host_id: self._host(row, lifecycle[row.host_id]) for row in rows}

    def list_hosts(self, *, include_retired: bool = False, transaction: ReadTransaction | None = None) -> list[Host]:
        with connection_in(self._store, transaction, "list_hosts") as conn:
            rows = conn.execute(self._store.select(s.hosts).order_by(*HOST_ORDER)).all()
            lifecycle = self._lifecycle_many(conn, [row.host_id for row in rows])
            return [
                self._host(row, lifecycle[row.host_id])
                for row in rows
                if include_retired or not lifecycle[row.host_id][0]
            ]

    def live_names(self, *, excluding: str | None = None) -> frozenset[str]:
        with self._store.read("live_names") as conn:
            return frozenset(self._live_names(conn, excluding))

    def high_water(self, host_id: str) -> int:
        with self._store.read("host_high_water") as conn:
            seq = conn.execute(
                self._store.select(s.host_high_water, s.host_high_water.c.seq).where(
                    s.host_high_water.c.host_id == host_id
                )
            ).scalar_one_or_none()
            return int(seq) if seq is not None else 0

    def usage_of(self, host_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, HostUsage]:
        with connection_in(self._store, transaction, "host_usage_of") as conn:
            return read_host_usage(self._store, conn, host_ids)

    # --- writes -------------------------------------------------------------

    def set_high_water(self, host_id: str, *, seq: int, expected: int, at: datetime, transaction: Transaction) -> None:
        advance_high_water(
            connection_for(self._store, transaction),
            s.host_high_water,
            s.host_high_water.c.host_id,
            host_id,
            seq=seq,
            expected=expected,
            at=at,
        )

    def record_external_usage(
        self,
        host_id: str,
        *,
        slug: str,
        name: str,
        sampled_at: datetime,
        windows_json: str,
        fingerprint: str | None,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        # Refresh-in-place per (host_id, slug): a replay re-writes the row, it never double-counts.
        usage = s.host_external_usage
        match = (usage.c.host_id == host_id, usage.c.slug == slug)
        with connection_in(self._store, transaction, "record_host_external_usage", write=True) as conn:
            if conn.execute(self._store.select(usage, usage.c.host_id).where(*match)).one_or_none() is None:
                conn.execute(
                    self._store.insert(usage).values(
                        host_id=host_id,
                        slug=slug,
                        name=name,
                        sampled_at=sampled_at,
                        windows=windows_json,
                        fingerprint=fingerprint,
                        updated_at=at,
                    )
                )
                return
            conn.execute(
                self._store.update(usage)
                .where(*match)
                .values(name=name, sampled_at=sampled_at, windows=windows_json, fingerprint=fingerprint, updated_at=at)
            )

    def record_external_usage_miss(
        self,
        host_id: str,
        *,
        slug: str,
        name: str,
        missed_at: datetime,
        reason: str,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        # Sibling to `record_external_usage`: its own table, never overwriting the sample row it joins at read.
        missed = s.host_external_usage_misses
        match = (missed.c.host_id == host_id, missed.c.slug == slug)
        with connection_in(self._store, transaction, "record_host_external_usage_miss", write=True) as conn:
            if conn.execute(self._store.select(missed, missed.c.host_id).where(*match)).one_or_none() is None:
                conn.execute(
                    self._store.insert(missed).values(
                        host_id=host_id, slug=slug, name=name, missed_at=missed_at, reason=reason, updated_at=at
                    )
                )
                return
            conn.execute(
                self._store.update(missed)
                .where(*match)
                .values(name=name, missed_at=missed_at, reason=reason, updated_at=at)
            )

    def add(
        self,
        addition: HostAddition,
        *,
        expected_runners: Mapping[str, int] | None = None,
        transaction: Transaction | None = None,
    ) -> None:
        with connection_in(self._store, transaction, "add_host", write=True) as conn:
            require_runner_lifecycles(conn, _expected(addition.adopt, expected_runners or {}))
            # The tenant-row lock the scoped write takes serializes two adds of one name.
            if addition.name in self._live_names(conn, None):
                raise HostNameTaken(addition.name)
            last = conn.execute(self._store.select(s.hosts, func.max(s.hosts.c.display_position))).scalar_one()
            conn.execute(
                self._store.insert(s.hosts).values(
                    host_id=addition.host_id,
                    display_position=(last or 0) + 1,
                    name=addition.name,
                    token_hash=addition.token_hash,
                    added_at=addition.at,
                    added_by=addition.by,
                )
            )
            self._place(conn, addition.host_id, addition.adopt)

    def move_host(self, host_id: str, *, before: str | None, after: str | None) -> Host:
        # Read after taking the same tenant lock as add and retirement. Keep retired rows in the
        # permutation so include_retired reads have the same total order.
        with self._store.write("move_host") as conn:
            rows = conn.execute(self._store.select(s.hosts).order_by(*HOST_ORDER)).all()
            by_id = {row.host_id: row for row in rows}
            anchor = before if before is not None else after
            participants = [host_id] if anchor is None else [host_id, anchor]
            lifecycle = self._lifecycle_many(conn, participants)
            for key in participants:
                if key not in by_id or lifecycle[key][0]:
                    raise HostOrderUnavailable(key)
            order = list(by_id)
            order.remove(host_id)
            index = 0 if anchor is None else order.index(anchor) + int(after is not None)
            order.insert(index, host_id)
            for position, key in enumerate(order, start=1):
                if by_id[key].display_position != position:
                    conn.execute(
                        self._store.update(s.hosts).where(s.hosts.c.host_id == key).values(display_position=position)
                    )
            return self._host(by_id[host_id], lifecycle[host_id])

    def record_report(self, host_id: str, report: HostReport, *, name: str | None, at: datetime) -> bool:
        refreshed: dict[str, object] = {
            "last_seen_at": at,
            "url": report.url,
            "redirect_uris": json.dumps(list(report.redirect_uris)),
            "urls": json.dumps(list(report.urls)),
            "workspaces": json.dumps(
                [
                    {"workspace_id": w.workspace_id, "env_capacity": w.env_capacity, "claim_limit": w.claim_limit}
                    for w in report.workspaces
                ]
            ),
            "subscriptions": json.dumps(
                [{"slug": d.slug, "name": d.name, "provider": d.provider} for d in report.subscriptions]
            ),
        }
        if name is not None:
            refreshed["name"] = name
        if report.mark is not UNSET:
            refreshed.update(mark_columns(report.mark))
        match = s.hosts.c.host_id == host_id
        with self._store.write("record_host_report") as conn:
            if not conn.execute(self._store.update(s.hosts).where(match).values(refreshed)).rowcount:
                raise LookupError(f"host {host_id!r} was never added")
            # The tenant-row lock the scoped write takes serializes a rename against an add or another rename, so the
            # domain's earlier check cannot go stale before this write lands.
            if name is not None and name in self._live_names(conn, host_id):
                raise HostNameTaken(name)
            # Stamped only while unset, so of two racing first reports exactly one reads as first.
            first = conn.execute(
                self._store.update(s.hosts).where(match, s.hosts.c.registered_at.is_(None)).values(registered_at=at)
            )
            return bool(first.rowcount)

    def record_mark(self, host: HostLifecycleVersion, mark: Mark, *, transaction: Transaction) -> None:
        conn = connection_for(self._store, transaction)
        require_host_lifecycle(conn, host.host_id, host.version)
        conn.execute(self._store.update(s.hosts).where(s.hosts.c.host_id == host.host_id).values(mark_columns(mark)))

    def adopt(
        self,
        host: HostLifecycleVersion,
        runner_ids: Sequence[str],
        *,
        expected_runners: Mapping[str, int],
        transaction: Transaction | None = None,
    ) -> None:
        with connection_in(self._store, transaction, "adopt_runners", write=True) as conn:
            require_host_lifecycle(conn, host.host_id, host.version)
            require_runner_lifecycles(conn, _expected(runner_ids, expected_runners))
            self._place(conn, host.host_id, runner_ids)

    def release(
        self,
        host: HostLifecycleVersion,
        runner_ids: Sequence[str],
        *,
        expected_runners: Mapping[str, int],
        transaction: Transaction | None = None,
    ) -> None:
        runners = s.runner_registrations
        with connection_in(self._store, transaction, "release_runners", write=True) as conn:
            require_host_lifecycle(conn, host.host_id, host.version)
            require_runner_lifecycles(conn, _expected(runner_ids, expected_runners))
            for runner_id in runner_ids:
                # A runner moved to another host since the release was decided appends no lifecycle fact, so its row
                # matching nothing here rolls the whole release back.
                released = conn.execute(
                    self._store.update(runners)
                    .where(runners.c.host_id == host.host_id, runners.c.runner_id == runner_id)
                    .values(host_id=None)
                )
                if not released.rowcount:
                    raise RunnerNotUnderHost(runner_id, host_id=host.host_id)

    def record_retirement(
        self,
        host: HostLifecycleVersion,
        *,
        fact: HostLifecycleFact | None,
        at: datetime,
        by: str,
        transaction: Transaction | None = None,
    ) -> tuple[int | None, int | None]:
        host_id = host.host_id
        with connection_in(self._store, transaction, "record_host_retirement", write=True) as conn:
            require_host_lifecycle(conn, host_id, host.version)
            fact_id = None
            if fact is not None:
                result = conn.execute(
                    self._store.insert(s.host_lifecycle_facts).values(
                        host_id=host_id, retired=fact.retired, set_at=fact.at, set_by=fact.by
                    )
                )
                fact_id = _inserted_id(result)
            return fact_id, self._revoke(conn, host_id, at=at, by=by)

    def revoke_token(self, host_id: str, *, at: datetime, by: str) -> int | None:
        # The revocation fact and the nulled hash land in one transaction, so a token always resolves or reads as
        # revoked; the row lock orders it against a concurrent rotation.
        with self._store.write("revoke_host_token") as conn:
            return self._revoke(conn, host_id, at=at, by=by)

    def rotate_token(self, rotation: HostTokenRotation) -> int | None:
        # The replaced hash's revocation and the new hash land in one transaction, and the row lock makes a
        # concurrent rotation read the hash this one stored, so every replaced hash is revoked.
        with self._store.write("rotate_host_token") as conn:
            replaced = _locked_token_hash(conn, rotation.host_id)
            revocation_id: int | None = None
            if replaced is not None:
                revocation_id = _inserted_id(
                    conn.execute(
                        self._store.insert(s.host_token_revocations).values(
                            host_id=rotation.host_id,
                            token_hash=replaced,
                            revoked_at=rotation.at,
                            revoked_by=rotation.by,
                        )
                    )
                )
            conn.execute(
                self._store.update(s.hosts)
                .where(s.hosts.c.host_id == rotation.host_id)
                .values(token_hash=rotation.token_hash)
            )
            return revocation_id

    # --- helpers ------------------------------------------------------------

    def _revoke(self, conn: Connection, host_id: str, *, at: datetime, by: str) -> int | None:
        token_hash = _locked_token_hash(conn, host_id)
        if token_hash is None:
            return None
        revocation_id = _inserted_id(
            conn.execute(
                self._store.insert(s.host_token_revocations).values(
                    host_id=host_id, token_hash=token_hash, revoked_at=at, revoked_by=by
                )
            )
        )
        conn.execute(self._store.update(s.hosts).where(s.hosts.c.host_id == host_id).values(token_hash=None))
        return revocation_id

    def _place(self, conn: Connection, host_id: str, runner_ids: Sequence[str]) -> None:
        """Place each runner under ``host_id`` iff it still stands alone; one that does not rolls the write back."""
        runners = s.runner_registrations
        for runner_id in runner_ids:
            placed = conn.execute(
                self._store.update(runners)
                .where(runners.c.runner_id == runner_id, runners.c.host_id.is_(None))
                .values(host_id=host_id)
            )
            if not placed.rowcount:
                raise RunnerAlreadyHosted(runner_id)

    def _live_names(self, conn: Connection, excluding: str | None) -> set[str]:
        hosts = s.hosts
        retired = newest_retired_select(statements_of(conn), s.host_lifecycle_facts, s.host_lifecycle_facts.c.host_id)
        query = self._store.select(hosts, hosts.c.name).where(hosts.c.host_id.not_in(retired))
        if excluding is not None:
            query = query.where(hosts.c.host_id != excluding)
        return set(conn.execute(query).scalars().all())

    @staticmethod
    def _lifecycle_many(conn: Connection, host_ids: Sequence[str]) -> dict[str, _Lifecycle]:
        """Every listed host's ``(retired, at, by, version)`` off its newest lifecycle fact, one query per id
        batch."""
        result: dict[str, _Lifecycle] = dict.fromkeys(host_ids, (False, None, None, 0))
        for batch in id_batches(list(host_ids)):
            rows = conn.execute(
                newest_fact_select(
                    statements_of(conn),
                    s.host_lifecycle_facts,
                    s.host_lifecycle_facts.c.host_id,
                    batch,
                    s.host_lifecycle_facts.c.host_id,
                    s.host_lifecycle_facts.c.retired,
                    s.host_lifecycle_facts.c.set_at,
                    s.host_lifecycle_facts.c.set_by,
                    s.host_lifecycle_facts.c.id,
                )
            ).all()
            for row in rows:
                result[row.host_id] = (
                    (True, row.set_at, row.set_by, row.id) if row.retired else (False, None, None, row.id)
                )
        return result

    @staticmethod
    def _host(row: Row[Any], lifecycle: _Lifecycle) -> Host:
        retired, retired_at, retired_by, lifecycle_version = lifecycle
        redirect_uris: list[str] = json.loads(row.redirect_uris) if row.redirect_uris else []
        workspaces: list[dict[str, Any]] = json.loads(row.workspaces) if row.workspaces else []
        subscriptions: list[dict[str, Any]] = json.loads(row.subscriptions) if row.subscriptions else []
        return Host(
            host_id=row.host_id,
            name=row.name,
            added_at=row.added_at,
            added_by=row.added_by,
            registered_at=row.registered_at,
            last_seen_at=row.last_seen_at,
            url=row.url,
            redirect_uris=tuple(redirect_uris),
            urls=origins_of(json.loads(row.urls) if row.urls else None, row.url),
            workspaces=tuple(
                HostWorkspace(
                    workspace_id=w["workspace_id"],
                    env_capacity=w.get("env_capacity"),
                    claim_limit=w.get("claim_limit", 1),
                )
                for w in workspaces
            ),
            subscriptions=tuple(
                DeclaredSubscription(slug=d["slug"], name=d["name"], provider=d["provider"]) for d in subscriptions
            ),
            token_hash=row.token_hash,
            retired=retired,
            retired_at=as_utc(retired_at) if retired_at is not None else None,
            retired_by=retired_by,
            lifecycle_version=lifecycle_version,
            mark=Mark.of(row.emoji, row.icon_digest),
        )


def _expected(runner_ids: Sequence[str], expected: Mapping[str, int]) -> dict[str, int]:
    """The lifecycle version each of ``runner_ids`` was decided on; :class:`ValueError` for one that carries none."""
    missing = [runner_id for runner_id in runner_ids if runner_id not in expected]
    if missing:
        raise ValueError(f"runners {', '.join(missing)} carry no lifecycle version the write was decided on")
    return {runner_id: expected[runner_id] for runner_id in runner_ids}


def _inserted_id(result: CursorResult[Any]) -> int:
    key = result.inserted_primary_key
    return int(key[0]) if key is not None else 0


_registry_conforms: type[IWriteHostRegistry] = HostRegistryStore
