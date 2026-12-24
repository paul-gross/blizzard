"""actors by id — every record naming who acted holds that person's user id, not their username.

In each column `_COLUMNS` lists, a username becomes its user's id. A value is left alone when it is NULL, is already a
user's id, matches no user, is one of the hub's own words in `_HUB_WORDS`, or — in a runner column — names a host of the
row's tenant, since a runner acting for itself is recorded by its host's name. The downgrade turns an id back into its
user's username in the same columns, except where the upgrade would have left that username alone: there the id stays,
so upgrading again loses nobody. Both directions update set-wise in batches of `_BATCH` rows, each batch picking only
rows still left to convert, so a run stopped after any batch reruns to the same end and a rerun changes nothing.
Revision ID: 20261223_0900_actors_by_id
Revises: 20261215_1000_runner_requeue_notes
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261223_0900_actors_by_id"
down_revision: str | None = "20261215_1000_runner_requeue_notes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Rows one batch updates at most.
_BATCH = 500

#: Values the hub records as the actor for itself; never a person, whatever user holds the username.
_HUB_WORDS = ("operator", "fold", "hub", "system", "migration", "bootstrap", "runner-ceiling")

#: Tables whose actor may be a host, recorded by its name.
_RUNNER_TABLES = frozenset(
    {
        "runner_registrations",
        "runner_pause_facts",
        "runner_lifecycle_facts",
        "runner_token_revocations",
        "runner_local_pause_facts",
    }
)

#: (table, actor column, primary key columns) for every column naming who acted.
_COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("chunk_stopped", "stopped_by", ("id",)),
    ("chunk_completed", "completed_by", ("id",)),
    ("chunk_deleted", "deleted_by", ("id",)),
    ("chunk_dependencies", "declared_by", ("dependency_id",)),
    ("chunk_dependencies", "released_by", ("dependency_id",)),
    ("question_answers", "answered_by", ("tenant_id", "question_id")),
    ("decision_resolutions", "resolved_by", ("decision_id",)),
    ("requeues", "requeued_by", ("id",)),
    ("chunk_restarts", "restarted_by", ("id",)),
    ("chunk_pause_facts", "set_by", ("id",)),
    ("hosts", "added_by", ("host_id",)),
    ("host_lifecycle_facts", "set_by", ("id",)),
    ("host_token_revocations", "revoked_by", ("id",)),
    ("runner_registrations", "added_by", ("runner_id",)),
    ("runner_pause_facts", "set_by", ("id",)),
    ("runner_lifecycle_facts", "set_by", ("id",)),
    ("runner_token_revocations", "revoked_by", ("id",)),
    ("runner_local_pause_facts", "set_by", ("id",)),
    ("routine_lifecycle_facts", "set_by", ("id",)),
    ("cadence_lifecycle_facts", "set_by", ("id",)),
    ("scope_lifecycle_facts", "set_by", ("id",)),
)

_WORDS = ", ".join(f"'{word}'" for word in _HUB_WORDS)


def _host_named(name: str) -> str:
    return f"EXISTS (SELECT 1 FROM hosts h WHERE h.name = {name} AND h.tenant_id = x.tenant_id)"


def _statement(table: str, column: str, pk: tuple[str, ...], *, to_ids: bool) -> sa.TextClause:
    """One batch's UPDATE: up to ``:batch`` candidate rows of ``table``, picked under the alias ``x``, rewritten."""
    if to_ids:
        replacement = f"(SELECT u.id FROM users u WHERE u.username = {table}.{column})"
        candidate = (
            f"x.{column} NOT IN ({_WORDS})"
            f" AND EXISTS (SELECT 1 FROM users u WHERE u.username = x.{column})"
            f" AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = x.{column})"
        )
        if table in _RUNNER_TABLES:
            candidate += f" AND NOT {_host_named(f'x.{column}')}"
    else:
        replacement = f"(SELECT u.username FROM users u WHERE u.id = {table}.{column})"
        kept = f"u.username NOT IN ({_WORDS})"
        if table in _RUNNER_TABLES:
            kept += f" AND NOT {_host_named('u.username')}"
        candidate = f"EXISTS (SELECT 1 FROM users u WHERE u.id = x.{column} AND {kept})"
    keys = ", ".join(pk)
    target = keys if len(pk) == 1 else f"({keys})"
    picked = ", ".join(f"x.{key}" for key in pk)
    return sa.text(
        f"UPDATE {table} SET {column} = {replacement} WHERE {target} IN "
        f"(SELECT {picked} FROM {table} x WHERE x.{column} IS NOT NULL AND {candidate} LIMIT :batch)"
    )


def _steps(bind: sa.Connection, *, to_ids: bool) -> Iterator[int]:
    """Run the conversion one batch at a time, yielding each batch's changed-row count; ends when none is left."""
    tables = set(sa.inspect(bind).get_table_names())
    for table, column, pk in _COLUMNS:
        if table not in tables:
            continue
        statement = _statement(table, column, pk, to_ids=to_ids)
        while changed := bind.execute(statement, {"batch": _BATCH}).rowcount:
            yield changed


def upgrade() -> None:
    for _ in _steps(op.get_bind(), to_ids=True):
        pass


def downgrade() -> None:
    for _ in _steps(op.get_bind(), to_ids=False):
        pass
