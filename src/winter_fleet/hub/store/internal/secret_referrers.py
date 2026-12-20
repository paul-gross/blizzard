"""The one query answering which active configured records reach a secret (package-private).

:func:`active_referrers` unions every referring kind: a credential names its secret, and a repository or work source
reaches it through the credential it acts with. Retired derives from each kind's newest lifecycle fact
(``bzh:facts-not-status``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import FromClause, Row, Table
from sqlalchemy.engine import Connection

from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.config.changes import ISecretReferences, RecordKind, RecordRef
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.store.internal.newest_fact import newest_retired_select
from winter_fleet.hub.store.schema import (
    credential_lifecycle_facts,
    credentials,
    repositories,
    repository_lifecycle_facts,
    work_source_lifecycle_facts,
    work_sources,
)
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_in

#: Each referring kind: its record table, its lifecycle-fact table, the id column keying both, and the slug column
#: labelling a record.
_REFERRING: tuple[tuple[RecordKind, Table, Table, str, str], ...] = (
    (RecordKind.CREDENTIAL, credentials, credential_lifecycle_facts, "credential_id", "slug"),
    (RecordKind.REPOSITORY, repositories, repository_lifecycle_facts, "repository_id", "slug"),
    (RecordKind.WORK_SOURCE, work_sources, work_source_lifecycle_facts, "work_source_id", "slug"),
)


def active_referrers(conn: Connection, secret_names: list[str]) -> dict[str, list[RecordRef]]:
    """For each secret name, the active records reaching it, ordered by kind then key."""
    found: dict[str, list[RecordRef]] = {name: [] for name in secret_names}
    if not secret_names:
        return found
    stmts = statements_of(conn)
    for kind, table, facts, key, label in _REFERRING:
        order = table.c[label]
        source: FromClause = table
        if table is not credentials:
            source = stmts.scope_join(
                table,
                credentials,
                (credentials.c.tenant_id == table.c.tenant_id) & (credentials.c.credential_id == table.c.credential_id),
            )
        rows: list[Row[Any]] = []
        for batch in id_batches(secret_names):
            rows.extend(
                conn.execute(
                    stmts.select(source, credentials.c.secret_name, table.c[key], order.label("label"))
                    .where(
                        credentials.c.secret_name.in_(batch),
                        table.c[key].not_in(newest_retired_select(stmts, facts, facts.c[key])),
                    )
                    .order_by(order)
                ).all()
            )
        rows.sort(key=lambda row: row.label)
        for row in rows:
            found[row.secret_name].append(RecordRef(kind, row[1], row.label))
    return found


class SecretReferrersStore:
    """The secret view's referrers adapter over the hub store."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def referrers_of(self, names: list[str], *, transaction: Transaction | None = None) -> dict[str, list[RecordRef]]:
        with connection_in(self._store, transaction, "referrers_of") as conn:
            return active_referrers(conn, names)


_secret_references_conforms: type[ISecretReferences] = SecretReferrersStore
