"""SQLAlchemy adapter for the fleet-registry seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only,
status derived (``bzh:facts-not-status``): each brake derives from the newest row of its
own fact table.
"""

from __future__ import annotations

import heapq
import json
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, Table

from winter_fleet.foundation.instants import as_utc, iso_utc
from winter_fleet.foundation.marks import Mark
from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion, RunnerLifecycleVersion
from winter_fleet.hub.domain.runners.registration import (
    DeclaredSubscription,
    IWriteRunnerRegistry,
    RecordedPause,
    RunnerAddition,
    RunnerBinding,
    RunnerCapability,
    RunnerDeclining,
    RunnerRegistration,
    ServedEntry,
    SubscriptionUsageMiss,
    SubscriptionUsageSample,
    TokenRotation,
)
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.host_order import HOST_ORDER
from winter_fleet.hub.store.internal.host_usage import read_host_rosters, read_host_usage, stored_usage_windows
from winter_fleet.hub.store.internal.lifecycle_versions import require_host_lifecycle, require_runner_lifecycles
from winter_fleet.hub.store.internal.mark_columns import mark_columns
from winter_fleet.hub.store.internal.newest_fact import newest_fact_select
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in

#: ``(retired, retired_at, retired_by, lifecycle_version)`` off a runner's newest lifecycle fact.
_Lifecycle = tuple[bool, datetime | None, str | None, int]


def locked_token_hash(conn: Connection, runner_id: str) -> str | None:
    """The runner's current token hash, read under its registration row's write lock — a no-op
    ``UPDATE`` as the transaction's first statement, then the read (``bzh:store-exclusive-write``;
    ``FOR UPDATE`` renders nothing on SQLite). ``conn`` is one a scoped ``write`` yielded, whose
    tenant both statements are confined to."""
    stmts = statements_of(conn)
    registrations = s.runner_registrations
    conn.execute(
        stmts.update(registrations)
        .where(registrations.c.runner_id == runner_id)
        .values(runner_id=registrations.c.runner_id)
    )
    return conn.execute(
        stmts.select(registrations, registrations.c.token_hash).where(registrations.c.runner_id == runner_id)
    ).scalar_one_or_none()


class RunnerRegistryStore:
    """Read-write fleet-registry adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------

    def get_runner(self, runner_id: str, *, transaction: Transaction | None = None) -> RunnerRegistration | None:
        with connection_in(self._store, transaction, "get_runner") as conn:
            row = conn.execute(
                self._store.select(s.runner_registrations).where(s.runner_registrations.c.runner_id == runner_id)
            ).one_or_none()
            if row is None:
                return None
            hosted = row.host_id is not None
            registration = self._registration(
                row,
                self._paused(conn, runner_id),
                self._local_pause_detail(conn, runner_id),
                [] if hosted else self._external_usage(conn, runner_id),
                [] if hosted else self._external_usage_misses(conn, runner_id),
                self._lifecycle(conn, runner_id),
            )
            return self._reading_hosts(conn, [registration])[0]

    def is_retired(self, runner_id: str) -> bool:
        with self._store.read("is_retired") as conn:
            return self._lifecycle(conn, runner_id)[0]

    def list_runners(
        self,
        *,
        include_retired: bool = False,
        host_id: str | None = None,
        transaction: ReadTransaction | None = None,
    ) -> list[RunnerRegistration]:
        with connection_in(self._store, transaction, "list_runners") as conn:
            runners, hosts = s.runner_registrations, s.hosts
            joined = self._store.scope_join(runners, hosts, runners.c.host_id == hosts.c.host_id, isouter=True)
            query = self._store.select(joined, *runners.c)
            if host_id is not None:
                query = query.where(s.runner_registrations.c.host_id == host_id)
            rows = conn.execute(
                query.order_by(hosts.c.host_id.is_(None), *HOST_ORDER, runners.c.added_at, runners.c.runner_id)
            ).all()
            return self._hydrate(conn, rows, include_retired=include_retired)

    def runners_under(
        self, host_ids: Iterable[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, list[RunnerRegistration]]:
        ids = list(dict.fromkeys(host_ids))
        if not ids:
            return {}
        registrations = s.runner_registrations
        with connection_in(self._store, transaction, "runners_under") as conn:
            rows = [
                row
                for batch in id_batches(ids)
                for row in conn.execute(
                    self._store.select(registrations)
                    .where(registrations.c.host_id.in_(batch))
                    .order_by(registrations.c.added_at, registrations.c.runner_id)
                )
            ]
            hydrated = self._hydrate(conn, rows, include_retired=True)
        by_host: dict[str, list[RunnerRegistration]] = {}
        for registration in hydrated:
            if registration.host_id is not None:
                by_host.setdefault(registration.host_id, []).append(registration)
        return by_host

    def runners_serving(self, project_id: str) -> frozenset[str]:
        registrations = s.runner_registrations
        with self._store.read("runners_serving") as conn:
            rows = conn.execute(
                self._store.select(registrations, registrations.c.runner_id, registrations.c.projects).where(
                    registrations.c.projects.contains(json.dumps(project_id), autoescape=True)
                )
            ).all()
        return frozenset(
            row.runner_id
            for row in rows
            if any(entry.project_id == project_id for entry in _served_entries(row.projects))
        )

    def get_runners(self, runner_ids: Iterable[str]) -> dict[str, RunnerRegistration]:
        ids = list(dict.fromkeys(runner_ids))
        if not ids:
            return {}
        registrations = s.runner_registrations
        with self._store.read("get_runners") as conn:
            rows = [
                row
                for batch in id_batches(ids)
                for row in conn.execute(self._store.select(registrations).where(registrations.c.runner_id.in_(batch)))
            ]
            return {r.runner_id: r for r in self._hydrate(conn, rows, include_retired=True)}

    def _hydrate(
        self, conn: Connection, rows: Sequence[Row[Any]], *, include_retired: bool
    ) -> list[RunnerRegistration]:
        """The registrations ``rows`` stand for, in row order — retired ones only when ``include_retired``."""
        runner_ids = [row.runner_id for row in rows]
        lifecycle = self.lifecycle_many(conn, runner_ids)
        if not include_retired:
            rows = [row for row in rows if not lifecycle[row.runner_id][0]]
            runner_ids = [row.runner_id for row in rows]
        paused = self.paused_many(conn, runner_ids)
        local_pause = self.local_pause_detail_many(conn, runner_ids)
        # A hosted runner's usage is its host's, so its own rows are not read.
        alone = [row.runner_id for row in rows if row.host_id is None]
        usage = self._external_usage_many(conn, alone)
        usage_misses = self._external_usage_misses_many(conn, alone)
        return self._reading_hosts(
            conn,
            [
                self._registration(
                    row,
                    paused[row.runner_id],
                    local_pause[row.runner_id],
                    usage.get(row.runner_id, []),
                    usage_misses.get(row.runner_id, []),
                    lifecycle[row.runner_id],
                )
                for row in rows
            ],
        )

    def _reading_hosts(self, conn: Connection, registrations: list[RunnerRegistration]) -> list[RunnerRegistration]:
        """Each hosted registration presenting its host's usage and roster, in two bulk reads however many hosts
        stand behind the page; a registration standing alone is returned as hydrated."""
        host_ids = sorted({r.host_id for r in registrations if r.host_id is not None})
        if not host_ids:
            return registrations
        usage = read_host_usage(self._store, conn, host_ids)
        rosters = read_host_rosters(self._store, conn, host_ids)
        return [
            r
            if r.host_id is None
            else r.reading_host_usage(usage[r.host_id].samples, usage[r.host_id].misses, rosters[r.host_id])
            for r in registrations
        ]

    def list_pause_facts_since(
        self, since: datetime, *, limit: int, runners: Collection[str] | None = None
    ) -> list[RecordedPause]:
        if runners is not None and not runners:
            return []
        with self._store.read("list_pause_facts_since") as conn:
            fleet_rows = self._newest_pause_rows(conn, s.runner_pause_facts, since, limit=limit, runners=runners)
            local_rows = self._newest_pause_rows(conn, s.runner_local_pause_facts, since, limit=limit, runners=runners)
        fleet = [
            RecordedPause(
                key=f"runner_pause_facts:{r.id}",
                at=r.set_at,
                runner_id=r.runner_id,
                local=False,
                paused=r.paused,
                by=r.set_by,
            )
            for r in fleet_rows
        ]
        local = [
            RecordedPause(
                key=f"runner_local_pause_facts:{r.id}",
                # `set_at` is the runner-machine's own clock, so a skewed one can float a
                # row out of this window — a known gap, not fixable without a schema change.
                at=r.set_at,
                runner_id=r.runner_id,
                local=True,
                paused=r.paused,
                by=r.set_by,
                reason=r.reason,
            )
            for r in local_rows
        ]
        return [*fleet, *local]

    def _newest_pause_rows(
        self, conn: Connection, table: Table, since: datetime, *, limit: int, runners: Collection[str] | None
    ) -> Sequence[Row[Any]]:
        """The newest ``limit`` rows of one pause-fact table at or after ``since``. A narrowed read caps each
        runner-id batch at ``limit``, then merges the batches and caps the merge."""
        query = (
            self._store.select(table)
            .where(table.c.set_at >= since)
            .order_by(table.c.set_at.desc(), table.c.id.desc())
            .limit(limit)
        )
        if runners is None:
            return conn.execute(query).all()
        rows = [
            row
            for batch in id_batches(sorted(runners))
            for row in conn.execute(query.where(table.c.runner_id.in_(batch)))
        ]
        return heapq.nlargest(limit, rows, key=lambda row: (row.set_at, row.id))

    def names_for(self, runner_ids: Iterable[str], *, transaction: ReadTransaction | None = None) -> dict[str, str]:
        ids = list(dict.fromkeys(runner_ids))
        names: dict[str, str] = {}
        if not ids:
            return names
        with connection_in(self._store, transaction, "names_for") as conn:
            for batch in id_batches(ids):
                rows = conn.execute(
                    self._store.select(
                        s.runner_registrations, s.runner_registrations.c.runner_id, s.runner_registrations.c.name
                    ).where(s.runner_registrations.c.runner_id.in_(batch))
                ).all()
                names.update({row.runner_id: row.name for row in rows})
        return names

    # --- writes -------------------------------------------------------------

    def add(
        self,
        addition: RunnerAddition,
        *,
        expected_host: HostLifecycleVersion | None = None,
        transaction: Transaction | None = None,
    ) -> None:
        if addition.host_id is not None and (expected_host is None or expected_host.host_id != addition.host_id):
            raise ValueError(f"an addition under host {addition.host_id} carries that host's lifecycle version")
        with connection_in(self._store, transaction, "add", write=True) as conn:
            if expected_host is not None:
                require_host_lifecycle(conn, expected_host.host_id, expected_host.version)
            conn.execute(
                self._store.insert(s.runner_registrations).values(
                    runner_id=addition.runner_id,
                    name=addition.name,
                    token_hash=addition.token_hash,
                    added_at=addition.at,
                    added_by=addition.by,
                    projects=_served_json(addition.served),
                    host_id=addition.host_id,
                )
            )

    def record_registration(
        self,
        runner_id: str,
        *,
        name: str | None = None,
        workspace_id: str,
        env_capacity: int | None,
        public_url: str | None = None,
        redirect_uris: tuple[str, ...] = (),
        capabilities: tuple[RunnerCapability, ...] = (),
        shell_checks: bool = False,
        subscriptions: tuple[DeclaredSubscription, ...] | None = None,
        gates: tuple[str, ...] = (),
        projects: tuple[ServedEntry, ...] | None = None,
        bindings: tuple[RunnerBinding, ...] | None = None,
        subscription: str | None = None,
        agents: int | None = None,
        declining: tuple[RunnerDeclining, ...] | None = None,
        version: str | None = None,
        mark: Mark | None | UnsetType = UNSET,
        at: datetime,
    ) -> bool:
        # Written unconditionally on every registration, `None`/empty verbatim included: the
        # overwrite on refresh is what converges a changed value on re-registration.
        redirect_uris_json = json.dumps(list(redirect_uris)) if redirect_uris else None
        capabilities_json = (
            json.dumps(
                [
                    {
                        "harness_id": c.harness_id,
                        "version": c.version,
                        "tiers": list(c.tiers),
                        "supported_models": list(c.supported_models),
                        "default": c.default,
                        "available": c.available,
                    }
                    for c in capabilities
                ]
            )
            if capabilities
            else None
        )
        # Unlike `capabilities`, an empty roster is kept distinct from an absent one:
        # `None` means the runner reported no roster, `[]` means it declared none.
        subscriptions_json = (
            json.dumps([{"slug": d.slug, "name": d.name, "provider": d.provider} for d in subscriptions])
            if subscriptions is not None
            else None
        )
        gates_json = json.dumps(list(gates)) if gates else None
        refreshed = {
            "workspace_id": workspace_id,
            "last_seen_at": at,
            "env_capacity": env_capacity,
            "public_url": public_url,
            "redirect_uris": redirect_uris_json,
            "capabilities": capabilities_json,
            "shell_checks": shell_checks,
            "subscriptions": subscriptions_json,
            "gates": gates_json,
            "bindings": _bindings_json(bindings),
            "subscription": subscription,
            "agents": agents,
            "declining": _declining_json(declining),
            "reported_version": version,
            "version_refusal": None,
            "version_judged_at": at,
        }
        if name is not None:
            refreshed["name"] = name
        # `None` leaves the stored declaration as it is; `()` stores an empty one, which serves nothing.
        if projects is not None:
            refreshed["projects"] = _served_json(projects)
        if mark is not UNSET:
            refreshed.update(mark_columns(mark))
        registration = s.runner_registrations.c.runner_id == runner_id
        with self._store.write("record_registration") as conn:
            if not conn.execute(
                self._store.update(s.runner_registrations).where(registration).values(refreshed)
            ).rowcount:
                raise LookupError(f"runner {runner_id!r} was never added")
            # Stamped only while unset, so of two racing first registrations exactly one reads as first.
            first = conn.execute(
                self._store.update(s.runner_registrations)
                .where(registration, s.runner_registrations.c.registered_at.is_(None))
                .values(registered_at=at)
            )
            return bool(first.rowcount)

    def record_mark(self, runner: RunnerLifecycleVersion, mark: Mark, *, transaction: Transaction) -> None:
        runners = s.runner_registrations
        conn = connection_for(self._store, transaction)
        require_runner_lifecycles(conn, {runner.runner_id: runner.version})
        conn.execute(
            self._store.update(runners).where(runners.c.runner_id == runner.runner_id).values(mark_columns(mark))
        )

    def record_version_refusal(
        self, runner_id: str, *, version: str | None, reason: VersionRefusalReason, at: datetime
    ) -> None:
        with self._store.write("record_version_refusal") as conn:
            if not conn.execute(
                self._store.update(s.runner_registrations)
                .where(s.runner_registrations.c.runner_id == runner_id)
                .values(reported_version=version, version_refusal=reason.value, version_judged_at=at)
            ).rowcount:
                raise LookupError(f"runner {runner_id!r} was never added")

    def touch_last_seen(self, runner_id: str, *, at: datetime) -> bool:
        with self._store.write("touch_last_seen") as conn:
            result = conn.execute(
                self._store.update(s.runner_registrations)
                .where(
                    s.runner_registrations.c.runner_id == runner_id,
                    s.runner_registrations.c.registered_at.is_not(None),
                )
                .values(last_seen_at=at)
            )
            return bool(result.rowcount)

    def record_pause(self, runner_id: str, *, paused: bool, at: datetime, by: str) -> int:
        with self._store.write("record_pause") as conn:
            result = conn.execute(
                self._store.insert(s.runner_pause_facts).values(
                    runner_id=runner_id, paused=paused, set_at=at, set_by=by
                )
            )
            key = result.inserted_primary_key
            return int(key[0]) if key is not None else 0

    def record_local_pause(
        self,
        runner_id: str,
        *,
        paused: bool,
        at: datetime,
        by: str,
        reason: str | None = None,
        transaction: Transaction | None = None,
    ) -> int:
        with connection_in(self._store, transaction, "record_local_pause", write=True) as conn:
            result = conn.execute(
                self._store.insert(s.runner_local_pause_facts).values(
                    runner_id=runner_id, paused=paused, set_at=at, set_by=by, reason=reason
                )
            )
            key = result.inserted_primary_key
            return int(key[0]) if key is not None else 0

    def record_external_usage(
        self,
        runner_id: str,
        *,
        slug: str,
        name: str,
        sampled_at: datetime,
        windows_json: str,
        fingerprint: str | None,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        # No FK, no known-runner requirement: the fact can legitimately arrive ahead of
        # the registration, and must not stall this runner's high-water mark waiting.
        # Upserts on (runner_id, slug) — one row per declared subscription,
        # so a sibling slug's row is untouched by this one's write.
        with connection_in(self._store, transaction, "record_external_usage", write=True) as conn:
            existing = conn.execute(
                self._store.select(s.runner_external_usage, s.runner_external_usage.c.runner_id).where(
                    s.runner_external_usage.c.runner_id == runner_id, s.runner_external_usage.c.slug == slug
                )
            ).one_or_none()
            if existing is None:
                conn.execute(
                    self._store.insert(s.runner_external_usage).values(
                        runner_id=runner_id,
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
                self._store.update(s.runner_external_usage)
                .where(s.runner_external_usage.c.runner_id == runner_id, s.runner_external_usage.c.slug == slug)
                .values(name=name, sampled_at=sampled_at, windows=windows_json, fingerprint=fingerprint, updated_at=at)
            )

    def record_external_usage_miss(
        self,
        runner_id: str,
        *,
        slug: str,
        name: str,
        missed_at: datetime,
        reason: str,
        at: datetime,
        transaction: Transaction | None = None,
    ) -> None:
        # Sibling to `record_external_usage`: same no-FK, no-known-runner-required upsert on
        # (runner_id, slug) — its own table, never overwriting the sample row it joins at read.
        with connection_in(self._store, transaction, "record_external_usage_miss", write=True) as conn:
            existing = conn.execute(
                self._store.select(s.runner_external_usage_misses, s.runner_external_usage_misses.c.runner_id).where(
                    s.runner_external_usage_misses.c.runner_id == runner_id,
                    s.runner_external_usage_misses.c.slug == slug,
                )
            ).one_or_none()
            if existing is None:
                conn.execute(
                    self._store.insert(s.runner_external_usage_misses).values(
                        runner_id=runner_id,
                        slug=slug,
                        name=name,
                        missed_at=missed_at,
                        reason=reason,
                        updated_at=at,
                    )
                )
                return
            conn.execute(
                self._store.update(s.runner_external_usage_misses)
                .where(
                    s.runner_external_usage_misses.c.runner_id == runner_id,
                    s.runner_external_usage_misses.c.slug == slug,
                )
                .values(name=name, missed_at=missed_at, reason=reason, updated_at=at)
            )

    def record_lifecycle(
        self,
        runner_id: str,
        *,
        retired: bool,
        at: datetime,
        by: str,
        expected_lifecycle: int,
        expected_host: HostLifecycleVersion | None = None,
        transaction: Transaction | None = None,
    ) -> int:
        with connection_in(self._store, transaction, "record_lifecycle", write=True) as conn:
            require_runner_lifecycles(conn, {runner_id: expected_lifecycle})
            if expected_host is not None:
                require_host_lifecycle(conn, expected_host.host_id, expected_host.version)
            result = conn.execute(
                self._store.insert(s.runner_lifecycle_facts).values(
                    runner_id=runner_id, retired=retired, set_at=at, set_by=by
                )
            )
            key = result.inserted_primary_key
            return int(key[0]) if key is not None else 0

    def revoke_token(
        self,
        runner_id: str,
        *,
        at: datetime,
        by: str,
        expected_lifecycle: int,
        transaction: Transaction | None = None,
    ) -> int | None:
        # The revocation fact and the nulled hash land in one transaction, so a token always resolves or
        # reads as revoked; the row lock orders it against a concurrent rotation.
        with connection_in(self._store, transaction, "revoke_token", write=True) as conn:
            require_runner_lifecycles(conn, {runner_id: expected_lifecycle})
            token_hash = locked_token_hash(conn, runner_id)
            if token_hash is None:
                return None
            result = conn.execute(
                self._store.insert(s.runner_token_revocations).values(
                    runner_id=runner_id, token_hash=token_hash, revoked_at=at, revoked_by=by
                )
            )
            conn.execute(
                self._store.update(s.runner_registrations)
                .where(s.runner_registrations.c.runner_id == runner_id)
                .values(token_hash=None)
            )
            key = result.inserted_primary_key
            return int(key[0]) if key is not None else 0

    def rotate_token(self, rotation: TokenRotation) -> int | None:
        # The replaced hash's revocation and the new hash land in one transaction, and the row lock makes a
        # concurrent rotation read the hash this one stored, so every replaced hash is revoked. The lifecycle check
        # opens the write: an enrollment decided on a lifecycle that has since moved writes nothing.
        with self._store.write("rotate_token") as conn:
            require_runner_lifecycles(conn, {rotation.runner_id: rotation.expected_lifecycle})
            replaced = locked_token_hash(conn, rotation.runner_id)
            revocation_id: int | None = None
            if replaced is not None:
                result = conn.execute(
                    self._store.insert(s.runner_token_revocations).values(
                        runner_id=rotation.runner_id,
                        token_hash=replaced,
                        revoked_at=rotation.at,
                        revoked_by=rotation.by,
                    )
                )
                key = result.inserted_primary_key
                revocation_id = int(key[0]) if key is not None else 0
            conn.execute(
                self._store.update(s.runner_registrations)
                .where(s.runner_registrations.c.runner_id == rotation.runner_id)
                .values(token_hash=rotation.token_hash)
            )
            return revocation_id

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _paused(conn: Connection, runner_id: str) -> bool:
        """Derive the fleet's brake from the newest pause/resume fact, default False."""
        return RunnerRegistryStore.paused_many(conn, [runner_id])[runner_id]

    @staticmethod
    def paused_many(conn: Connection, runner_ids: Sequence[str]) -> dict[str, bool]:
        """``_paused``'s grouped sibling and its one home — every listed runner's fleet
        brake off its own newest pause/resume fact, one query for every id in
        ``runner_ids`` rather than one query per runner (`list_runners`)."""
        result = dict.fromkeys(runner_ids, False)
        if not runner_ids:
            return result
        newest: dict[str, bool] = {}
        for batch in id_batches(runner_ids):
            rows = conn.execute(
                newest_fact_select(
                    statements_of(conn),
                    s.runner_pause_facts,
                    s.runner_pause_facts.c.runner_id,
                    batch,
                    s.runner_pause_facts.c.runner_id,
                    s.runner_pause_facts.c.paused,
                )
            ).all()
            for row in rows:
                newest[row.runner_id] = row.paused
        result.update(newest)
        return result

    @staticmethod
    def _lifecycle(conn: Connection, runner_id: str) -> _Lifecycle:
        """The runner's retirement, off its newest lifecycle fact."""
        return RunnerRegistryStore.lifecycle_many(conn, [runner_id])[runner_id]

    @staticmethod
    def lifecycle_many(conn: Connection, runner_ids: Sequence[str]) -> dict[str, _Lifecycle]:
        """``_lifecycle``'s grouped sibling — every listed runner's ``(retired, at, by, version)`` off
        its newest lifecycle fact, one query per id batch. Defaults ``(False, None, None, 0)``,
        and a reinstated runner's newest fact nulls ``at``/``by``."""
        result: dict[str, _Lifecycle] = dict.fromkeys(runner_ids, (False, None, None, 0))
        if not runner_ids:
            return result
        for batch in id_batches(runner_ids):
            rows = conn.execute(
                newest_fact_select(
                    statements_of(conn),
                    s.runner_lifecycle_facts,
                    s.runner_lifecycle_facts.c.runner_id,
                    batch,
                    s.runner_lifecycle_facts.c.runner_id,
                    s.runner_lifecycle_facts.c.retired,
                    s.runner_lifecycle_facts.c.set_at,
                    s.runner_lifecycle_facts.c.set_by,
                    s.runner_lifecycle_facts.c.id,
                )
            ).all()
            for row in rows:
                result[row.runner_id] = (
                    (True, row.set_at, row.set_by, row.id) if row.retired else (False, None, None, row.id)
                )
        return result

    @staticmethod
    def _local_pause_detail(conn: Connection, runner_id: str) -> tuple[bool, str | None, str | None]:
        """The runner's own brake plus its cause, off the newest fact."""
        return RunnerRegistryStore.local_pause_detail_many(conn, [runner_id])[runner_id]

    @staticmethod
    def local_pause_detail_many(
        conn: Connection, runner_ids: Sequence[str]
    ) -> dict[str, tuple[bool, str | None, str | None]]:
        """``_local_pause_detail``'s grouped sibling and its one home — every listed
        runner's own brake plus its cause, off its own newest fact, one query for every id
        in ``runner_ids`` rather than one query per runner (`list_runners`).

        Defaults ``(False, None, None)``, and ``by``/``reason`` are nulled once a runner's
        newest fact is a *resume* — a stale cause must not outlive the brake it named."""
        result: dict[str, tuple[bool, str | None, str | None]] = dict.fromkeys(runner_ids, (False, None, None))
        if not runner_ids:
            return result
        newest: dict[str, tuple[bool, str | None, str | None]] = {}
        for batch in id_batches(runner_ids):
            rows = conn.execute(
                newest_fact_select(
                    statements_of(conn),
                    s.runner_local_pause_facts,
                    s.runner_local_pause_facts.c.runner_id,
                    batch,
                    s.runner_local_pause_facts.c.runner_id,
                    s.runner_local_pause_facts.c.paused,
                    s.runner_local_pause_facts.c.set_by,
                    s.runner_local_pause_facts.c.reason,
                )
            ).all()
            for row in rows:
                newest[row.runner_id] = (row.paused, row.set_by, row.reason)
        for runner_id, (paused, set_by, reason) in newest.items():
            result[runner_id] = (True, set_by, reason) if paused else (False, None, None)
        return result

    @staticmethod
    def _external_usage(conn: Connection, runner_id: str) -> list[tuple[str, str, datetime, str, str | None]]:
        """Every reported subscription's newest sample for this runner, raw,
        one row per slug. Empty for a runner that has never reported one."""
        return RunnerRegistryStore._external_usage_many(conn, [runner_id])[runner_id]

    @staticmethod
    def _external_usage_many(
        conn: Connection, runner_ids: Sequence[str]
    ) -> dict[str, list[tuple[str, str, datetime, str, str | None]]]:
        """``_external_usage``'s grouped sibling and its one home — every listed runner's
        reported subscriptions, raw, one row per slug — ``(slug, name, sampled_at,
        windows_json, fingerprint)`` tuples — one query for every id in ``runner_ids`` rather than one
        query per runner (`list_runners`)."""
        grouped: dict[str, list[tuple[str, str, datetime, str, str | None]]] = {
            runner_id: [] for runner_id in runner_ids
        }
        if not runner_ids:
            return grouped
        for batch in id_batches(runner_ids):
            rows = conn.execute(
                statements_of(conn)
                .select(
                    s.runner_external_usage,
                    s.runner_external_usage.c.runner_id,
                    s.runner_external_usage.c.slug,
                    s.runner_external_usage.c.name,
                    s.runner_external_usage.c.sampled_at,
                    s.runner_external_usage.c.windows,
                    s.runner_external_usage.c.fingerprint,
                )
                .where(s.runner_external_usage.c.runner_id.in_(batch))
                .order_by(s.runner_external_usage.c.runner_id, s.runner_external_usage.c.slug)
            ).all()
            for row in rows:
                grouped[row.runner_id].append((row.slug, row.name, row.sampled_at, row.windows, row.fingerprint))
        return grouped

    @staticmethod
    def _external_usage_misses(conn: Connection, runner_id: str) -> list[tuple[str, str, datetime, str]]:
        """Every reported subscription's newest miss for this runner, raw,
        one row per slug. Empty for a runner that has never reported one."""
        return RunnerRegistryStore._external_usage_misses_many(conn, [runner_id])[runner_id]

    @staticmethod
    def _external_usage_misses_many(
        conn: Connection, runner_ids: Sequence[str]
    ) -> dict[str, list[tuple[str, str, datetime, str]]]:
        """``_external_usage_misses``'s grouped sibling and its one home — every listed
        runner's reported subscription misses, raw, one row per slug — ``(slug, name,
        missed_at, reason)`` tuples — one query for every id in ``runner_ids`` rather than
        one query per runner (`list_runners`)."""
        grouped: dict[str, list[tuple[str, str, datetime, str]]] = {runner_id: [] for runner_id in runner_ids}
        if not runner_ids:
            return grouped
        for batch in id_batches(runner_ids):
            rows = conn.execute(
                statements_of(conn)
                .select(
                    s.runner_external_usage_misses,
                    s.runner_external_usage_misses.c.runner_id,
                    s.runner_external_usage_misses.c.slug,
                    s.runner_external_usage_misses.c.name,
                    s.runner_external_usage_misses.c.missed_at,
                    s.runner_external_usage_misses.c.reason,
                )
                .where(s.runner_external_usage_misses.c.runner_id.in_(batch))
                .order_by(s.runner_external_usage_misses.c.runner_id, s.runner_external_usage_misses.c.slug)
            ).all()
            for row in rows:
                grouped[row.runner_id].append((row.slug, row.name, row.missed_at, row.reason))
        return grouped

    @staticmethod
    def _registration(
        row: Row[Any],
        hub_paused: bool,
        local_pause_detail: tuple[bool, str | None, str | None],
        external_usage: list[tuple[str, str, datetime, str, str | None]],
        external_usage_misses: list[tuple[str, str, datetime, str]],
        lifecycle: _Lifecycle,
    ) -> RunnerRegistration:
        retired, retired_at, retired_by, lifecycle_version = lifecycle
        locally_paused, locally_paused_by, locally_paused_reason = local_pause_detail
        subscription_usage = tuple(
            SubscriptionUsageSample(
                slug=slug,
                name=name,
                sampled_at=sampled_at,
                windows=stored_usage_windows(windows_json),
                fingerprint=fingerprint,
            )
            for slug, name, sampled_at, windows_json, fingerprint in external_usage
        )
        subscription_usage_misses = tuple(
            SubscriptionUsageMiss(slug=slug, name=name, missed_at=missed_at, reason=reason)
            for slug, name, missed_at, reason in external_usage_misses
        )
        capability_entries: list[dict[str, Any]] = json.loads(row.capabilities) if row.capabilities else []
        subscription_entries: list[dict[str, Any]] | None = (
            json.loads(row.subscriptions) if row.subscriptions is not None else None
        )
        redirect_uris: list[str] = json.loads(row.redirect_uris) if row.redirect_uris else []
        gates: list[str] = json.loads(row.gates) if row.gates else []
        binding_entries: list[dict[str, Any]] | None = json.loads(row.bindings) if row.bindings is not None else None
        declining_entries: list[dict[str, Any]] = json.loads(row.declining) if row.declining else []
        capabilities = tuple(
            RunnerCapability(
                harness_id=c["harness_id"],
                version=c.get("version"),
                tiers=tuple(c.get("tiers") or ()),
                supported_models=tuple(c.get("supported_models") or ()),
                default=bool(c.get("default", False)),
                available=bool(c.get("available", True)),
            )
            for c in capability_entries
        )
        # `NULL` (no roster reported) stays `None`; `"[]"` (an empty declared roster)
        # decodes to `()`, not `None` — the absent/empty distinction is kept.
        declared_subscriptions = (
            tuple(
                DeclaredSubscription(slug=d["slug"], name=d["name"], provider=d["provider"])
                for d in subscription_entries
            )
            if subscription_entries is not None
            else None
        )
        return RunnerRegistration(
            runner_id=row.runner_id,
            name=row.name,
            added_at=row.added_at,
            added_by=row.added_by,
            workspace_id=row.workspace_id,
            registered_at=row.registered_at,
            last_seen_at=row.last_seen_at,
            hub_paused=hub_paused,
            locally_paused=locally_paused,
            locally_paused_by=locally_paused_by,
            locally_paused_reason=locally_paused_reason,
            token_hash=row.token_hash,
            env_capacity=row.env_capacity,
            public_url=row.public_url,
            redirect_uris=tuple(redirect_uris),
            subscription_usage=subscription_usage,
            subscription_usage_misses=subscription_usage_misses,
            capabilities=capabilities,
            shell_checks=row.shell_checks,
            declared_subscriptions=declared_subscriptions,
            retired=retired,
            retired_at=as_utc(retired_at) if retired_at is not None else None,
            retired_by=retired_by,
            lifecycle_version=lifecycle_version,
            gates=tuple(gates),
            host_id=row.host_id,
            bindings=(
                tuple(RunnerBinding(b["project"], b["workspace_id"]) for b in binding_entries)
                if binding_entries is not None
                else None
            ),
            subscription=row.subscription,
            agents=row.agents,
            declining=tuple(
                RunnerDeclining(
                    lever=d["lever"],
                    detail=d["detail"],
                    subscription=d.get("subscription"),
                    until=None if d.get("until") is None else as_utc(datetime.fromisoformat(d["until"])),
                )
                for d in declining_entries
            ),
            reported_version=row.reported_version,
            version_refusal=None if row.version_refusal is None else VersionRefusalReason(row.version_refusal),
            version_judged_at=row.version_judged_at,
            served=_served_entries(row.projects),
            mark=Mark.of(row.emoji, row.icon_digest),
        )


def _served_entries(stored: str | None) -> tuple[ServedEntry, ...]:
    """The served declaration decoded from its stored column — ``_served_json``'s inverse; ``NULL`` serves nothing."""
    entries: list[dict[str, Any]] = json.loads(stored) if stored else []
    return tuple(ServedEntry(entry=e["entry"], project_id=e.get("project_id")) for e in entries)


def _served_json(served: tuple[ServedEntry, ...]) -> str:
    """The served declaration as stored: a JSON list of ``{entry, project_id}``, ``[]`` when it serves nothing."""
    return json.dumps([{"entry": e.entry, "project_id": e.project_id} for e in served])


def _bindings_json(bindings: tuple[RunnerBinding, ...] | None) -> str | None:
    """The declared bindings as stored: a JSON list of ``{project, workspace_id}``; ``NULL`` for none sent,
    kept distinct from ``[]``."""
    if bindings is None:
        return None
    return json.dumps([{"project": b.project, "workspace_id": b.workspace_id} for b in bindings])


def _declining_json(declining: tuple[RunnerDeclining, ...] | None) -> str | None:
    """The reported declining reasons as stored: a JSON list of ``{lever, detail, subscription, until}`` with ``until``
    an ISO UTC instant; ``NULL`` for none sent, which reads back as none declining, as ``[]`` does."""
    if declining is None:
        return None
    return json.dumps(
        [
            {
                "lever": d.lever,
                "detail": d.detail,
                "subscription": d.subscription,
                "until": None if d.until is None else iso_utc(d.until),
            }
            for d in declining
        ]
    )


_registry_conforms: type[IWriteRunnerRegistry] = RunnerRegistryStore
