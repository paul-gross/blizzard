"""The host's private workspace and subscription row reads (package-private).

Host-scoped: a workspace or subscription is a fact about this host, never a runner's, so its statements carry no runner
equality."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Column, Connection, Row, Select, Table, select

from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.host_records.model import HostRecord, RecordFactOp
from winter_fleet.runner.store.schema import (
    host_subscription_facts,
    host_subscriptions,
    host_workspace_facts,
    host_workspaces,
)

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "host_settings"


@dataclass(frozen=True)
class HostRecordRows:
    """One kind's row table and fact table, and how its rows read back as records; ``columns`` are the settings kept
    as their own columns rather than in the ``settings`` JSON. Statements participate in the supplied transaction."""

    kind: RecordKind
    rows: Table
    facts: Table
    key: str
    columns: tuple[str, ...] = ()

    def key_column(self, table: Table) -> Column[Any]:
        return table.c[self.key]

    def select(self) -> Select[Any]:
        """The kind's rows, each beside its newest lifecycle fact."""
        newest = (
            select(self.facts.c.op)
            .where(self.key_column(self.facts) == self.key_column(self.rows))
            .order_by(self.facts.c.id.desc())
            .limit(1)
            .scalar_subquery()
            .label("newest_fact")
        )
        return select(self.rows, newest)

    def every(self, conn: Connection) -> tuple[HostRecord, ...]:
        """Every record of the kind, retired ones included, in key order."""
        return tuple(map(self.record, conn.execute(self.select().order_by(self.key_column(self.rows))).all()))

    def record(self, row: Row[Any]) -> HostRecord:
        settings: dict[str, object] = json.loads(row.settings)
        own: Mapping[str, object] = {column: getattr(row, column) for column in self.columns}
        return HostRecord(
            kind=self.kind,
            key=str(getattr(row, self.key)),
            revision=int(row.revision),
            settings={**own, **settings},
            retired=row.newest_fact == str(RecordFactOp.RETIRED),
        )


WORKSPACE_ROWS = HostRecordRows(RecordKind.WORKSPACE, host_workspaces, host_workspace_facts, "workspace_id")
#: A subscription's immutable ``provider`` is its own column.
SUBSCRIPTION_ROWS = HostRecordRows(
    RecordKind.SUBSCRIPTION, host_subscriptions, host_subscription_facts, "slug", ("provider",)
)
