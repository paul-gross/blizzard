"""SQLAlchemy adapter for the hub-owned work item repository seam
(package-private). All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``).
Timestamps arrive already stamped (``bzh:injected-clock``).
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, desc
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.foundation.work_items import WorkItemClosure
from winter_fleet.hub.domain.chunk.ingest import IWorkItemProjectRead
from winter_fleet.hub.domain.chunk.model import (
    HubWorkItem,
    WorkItemAuthor,
    WorkItemAuthorKind,
    WorkRef,
    work_item_lock,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction
from winter_fleet.hub.domain.operations.delete import IHubItemWithdrawals
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository, IWriteWorkItemRepository
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for, connection_in


class WorkItemStore:
    """The only implementation of :class:`~winter_fleet.hub.domain.chunk.model.IReadWorkItemRepository`
    / :class:`~winter_fleet.hub.domain.chunk.model.IWriteWorkItemRepository`, confined to
    ``store/internal/`` (``bzh:repository-split``)."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    @property
    def store(self) -> ScopedConnections:
        return self._store

    def get(self, source: str, ref: str, *, transaction: Transaction | None = None) -> HubWorkItem | None:
        with connection_in(self._store, transaction, "get") as conn:
            row = conn.execute(
                self._store.select(s.work_items).where(s.work_items.c.source == source, s.work_items.c.ref == ref)
            ).one_or_none()
        return self._record(row) if row is not None else None

    def list(self, source: str, *, limit: int = 200, projects: Collection[str] | None = None) -> list[HubWorkItem]:
        query = self._store.select(s.work_items).where(s.work_items.c.source == source)
        if projects is not None:
            query = query.where(s.work_items.c.project_id.in_(sorted(projects)))
        with self._store.read("list") as conn:
            rows = conn.execute(
                query
                # created_at is not unique; the ULID work_item_id breaks the tie lexically by creation, as
                # src/winter_fleet/hub/store/internal/graph_store.py's get_enabled_by_name does (bzh:sql-portable).
                .order_by(desc(s.work_items.c.created_at), desc(s.work_items.c.work_item_id)).limit(limit)
            ).all()
        return [self._record(row) for row in rows]

    def get_many(self, pointers: Sequence[WorkRef]) -> dict[WorkRef, HubWorkItem]:
        """``get``'s batched sibling — ``work_items`` carries no cross-source uniqueness
        on ``ref`` alone, so pointers are grouped by ``source`` first and each source's
        refs batched through a plain single-column ``IN`` (``bzh:sql-portable``)."""
        if not pointers:
            return {}
        refs_by_source: dict[str, list[str]] = defaultdict(list)
        for pointer in pointers:
            refs_by_source[pointer.source].append(pointer.ref)

        result: dict[WorkRef, HubWorkItem] = {}
        with self._store.read("get_many") as conn:
            for source, refs in refs_by_source.items():
                for batch in id_batches(refs):
                    rows = conn.execute(
                        self._store.select(s.work_items).where(
                            s.work_items.c.source == source, s.work_items.c.ref.in_(batch)
                        )
                    ).all()
                    for row in rows:
                        result[WorkRef(source=row.source, ref=row.ref)] = self._record(row)
        return result

    def create(
        self,
        *,
        pointer: WorkRef,
        title: str,
        body: str,
        author: WorkItemAuthor,
        stated_priority: str | None,
        at: datetime,
        project_id: ProjectId | None,
        routine_name: str | None = None,
        scope_slug: str | None = None,
        run_mode: str | None = None,
        transaction: Transaction | None = None,
    ) -> HubWorkItem:
        with connection_in(self._store, transaction, "create", write=True) as conn:
            work_item_id = self._insert_item(
                conn,
                source=pointer.source,
                ref=pointer.ref,
                title=title,
                body=body,
                author=author,
                stated_priority=stated_priority,
                at=at,
                project_id=project_id,
                routine_name=routine_name,
                scope_slug=scope_slug,
                run_mode=run_mode,
            )
        return HubWorkItem(
            work_item_id=work_item_id,
            project_id=project_id,
            source=pointer.source,
            ref=pointer.ref,
            title=title,
            body=body,
            author=author,
            stated_priority=stated_priority,
            created_at=at,
            edited_at=at,
            routine_name=routine_name,
            scope_slug=scope_slug,
            run_mode=run_mode,
        )

    @staticmethod
    def _insert_item(
        conn: Connection,
        *,
        source: str,
        ref: str,
        title: str,
        body: str,
        author: WorkItemAuthor,
        stated_priority: str | None,
        at: datetime,
        project_id: ProjectId | None,
        routine_name: str | None = None,
        scope_slug: str | None = None,
        run_mode: str | None = None,
    ) -> str:
        """Insert one ``work_items`` row on ``conn``, open, in ``project_id`` — the project its chunk is
        minted into — and return its minted id.
        ``routine_name``/``scope_slug``/``run_mode`` are a routine run's own indexed
        values — ``None`` for every other item."""
        work_item_id = Id.mint_at(IdPrefix.WORK_ITEM, at).value
        author_payload = _author_payload(author)
        conn.execute(
            statements_of(conn)
            .insert(s.work_items)
            .values(
                work_item_id=work_item_id,
                source=source,
                ref=ref,
                title=title,
                body=body,
                author_kind=author.kind.value,
                author_payload=json.dumps(author_payload),
                stated_priority=stated_priority,
                created_at=at,
                edited_at=at,
                closed_at=None,
                closure=None,
                routine_name=routine_name,
                scope_slug=scope_slug,
                run_mode=run_mode,
                # A chunk built by hand carrying no project names none; the scoped insert decides.
                **({"project_id": project_id} if project_id is not None else {}),
            )
        )
        return work_item_id

    def edit(
        self,
        source: str,
        ref: str,
        *,
        title: str,
        body: str,
        stated_priority: str | None,
        at: datetime,
        transaction: LockedTransaction,
    ) -> HubWorkItem:
        conn = connection_for(self._store, transaction, key=work_item_lock(WorkRef(source=source, ref=ref)))
        conn.execute(
            statements_of(conn)
            .update(s.work_items)
            .where(s.work_items.c.source == source, s.work_items.c.ref == ref)
            .values(title=title, body=body, stated_priority=stated_priority, edited_at=at)
        )
        return self._fetch(conn, source, ref)

    def close(
        self, source: str, ref: str, *, closure: WorkItemClosure, at: datetime, transaction: LockedTransaction
    ) -> HubWorkItem:
        conn = connection_for(self._store, transaction, key=work_item_lock(WorkRef(source=source, ref=ref)))
        self._close_conn(conn, source, ref, closure=closure, at=at)
        return self._fetch(conn, source, ref)

    def withdraw_open(self, pointer: WorkRef, *, at: datetime, transaction: LockedTransaction) -> None:
        conn = connection_for(self._store, transaction, key=work_item_lock(pointer))
        self._close_conn(conn, pointer.source, pointer.ref, closure=WorkItemClosure.WITHDRAWN, at=at)

    def closures(
        self, pointers: Sequence[WorkRef], *, transaction: Transaction | None = None
    ) -> dict[WorkRef, WorkItemClosure | None]:
        if not pointers:
            return {}
        refs_by_source: dict[str, list[str]] = defaultdict(list)
        for pointer in pointers:
            refs_by_source[pointer.source].append(pointer.ref)
        result: dict[WorkRef, WorkItemClosure | None] = {}
        with connection_in(self._store, transaction, "closures") as conn:
            for source, refs in refs_by_source.items():
                for batch in id_batches(refs):
                    rows = conn.execute(
                        statements_of(conn)
                        .select(s.work_items)
                        .where(s.work_items.c.source == source, s.work_items.c.ref.in_(batch))
                    ).all()
                    for row in rows:
                        closure = WorkItemClosure(row.closure) if row.closure is not None else None
                        result[WorkRef(source=row.source, ref=row.ref)] = closure
        return result

    @staticmethod
    def _fetch(conn: Connection, source: str, ref: str) -> HubWorkItem:
        row = conn.execute(
            statements_of(conn).select(s.work_items).where(s.work_items.c.source == source, s.work_items.c.ref == ref)
        ).one()
        return WorkItemStore._record(row)

    @staticmethod
    def _close_conn(conn: Connection, source: str, ref: str, *, closure: WorkItemClosure, at: datetime) -> None:
        """Writes the item's closure on the caller's connection, inside the caller's transaction."""
        conn.execute(
            statements_of(conn)
            .update(s.work_items)
            .where(s.work_items.c.source == source, s.work_items.c.ref == ref)
            .values(closed_at=at, closure=closure.value)
        )

    def allocate_ref(self, source: str) -> str:
        """The next ``ref`` for ``source``, from its ``work_item_sequence`` counter row.

        The counter is keyed ``(tenant_id, source)``, so each tenant numbers its own
        sources from 1. A source's first-ever allocation in the tenant has no counter row
        yet: optimistically insert one naming ``ref=1`` in its own transaction; a losing
        concurrent first allocation gets ``IntegrityError`` on that primary key and falls
        through to the already-exists path below, which increments the now-present row and
        returns the new value via ``RETURNING`` — a single portable statement
        (``bzh:sql-portable``) that lets postgres's row lock serialize concurrent winners on
        an existing row."""
        try:
            with self._store.write("allocate_ref", expect=(IntegrityError,)) as conn:
                conn.execute(self._store.insert(s.work_item_sequence).values(source=source, next_ref=2))
            return "1"
        except IntegrityError:
            pass
        with self._store.write("allocate_ref") as conn:
            row = conn.execute(
                self._store.update(s.work_item_sequence)
                .where(s.work_item_sequence.c.source == source)
                .values(next_ref=s.work_item_sequence.c.next_ref + 1)
                .returning(s.work_item_sequence.c.next_ref)
            ).one()
        return str(row.next_ref - 1)

    @staticmethod
    def _record(row: Row[Any]) -> HubWorkItem:
        payload = json.loads(row.author_payload)
        author_kind = WorkItemAuthorKind(row.author_kind)
        author = _author_of(author_kind, payload)
        return HubWorkItem(
            work_item_id=row.work_item_id,
            source=row.source,
            ref=row.ref,
            title=row.title,
            body=row.body,
            author=author,
            stated_priority=row.stated_priority,
            created_at=row.created_at,
            edited_at=row.edited_at,
            closed_at=row.closed_at,
            closure=WorkItemClosure(row.closure) if row.closure is not None else None,
            routine_name=row.routine_name,
            scope_slug=row.scope_slug,
            run_mode=row.run_mode,
            project_id=row.project_id,
        )


def _author_payload(author: WorkItemAuthor) -> dict[str, str | None]:
    """``author``'s ``author_payload`` JSON object, shaped by its kind."""
    match author.kind:
        case WorkItemAuthorKind.USER:
            return {"user_id": author.user_id}
        case WorkItemAuthorKind.FLEET:
            return {"runner_id": author.runner_id, "chunk_id": author.chunk_id, "node_name": author.node_name}
        case WorkItemAuthorKind.CADENCE:
            return {"cadence_id": author.cadence_id, "chore_id": author.chore_id}


def _author_of(kind: WorkItemAuthorKind, payload: dict[str, Any]) -> WorkItemAuthor:
    """The author an ``author_kind`` and its decoded ``author_payload`` name."""
    match kind:
        case WorkItemAuthorKind.USER:
            return WorkItemAuthor.user(payload["user_id"])
        case WorkItemAuthorKind.FLEET:
            return WorkItemAuthor.fleet(
                runner_id=payload["runner_id"], chunk_id=payload["chunk_id"], node_name=payload["node_name"]
            )
        case WorkItemAuthorKind.CADENCE:
            return WorkItemAuthor.cadence(payload["cadence_id"], payload["chore_id"])


_work_item_store_conforms: type[IWriteWorkItemRepository] = WorkItemStore
_work_item_read_conforms: type[IReadWorkItemRepository] = WorkItemStore
_work_item_project_conforms: type[IWorkItemProjectRead] = WorkItemStore
_work_item_withdrawals_conform: type[IHubItemWithdrawals] = WorkItemStore
