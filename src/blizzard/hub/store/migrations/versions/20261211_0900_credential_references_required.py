"""credential references required — repositories and work sources keyed on their credential, the secret column gone.

Before anything is written, the upgrade is refused, naming each record by tenant and slug, retired ones included, for
any repository or work source whose ``credential_id`` is null, names no credential, or names another tenant's
credential. Then each table, in a batch of its own, drops ``secret_name`` and its foreign key onto ``secrets``
(``fk_repositories_secrets``, ``fk_work_sources_secrets``), tightens ``credential_id`` to NOT NULL, and keys it with
the tenant under a foreign key onto ``credentials (tenant_id, credential_id)`` (``fk_repositories_credentials``,
``fk_work_sources_credentials``). Each table's step inspects first and skips what a stopped run already did.

The downgrade adds ``secret_name`` back and fills it from each record's credential, tightens
``repositories.secret_name`` to NOT NULL — ``work_sources.secret_name`` stays nullable, as it was — restores its
foreign key onto ``secrets``, drops the foreign key onto ``credentials``, and makes ``credential_id`` nullable again.
Revision ID: 20261211_0900_credential_references_required
Revises: 20261210_0900_usage_effort
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261211_0900_credential_references_required"
down_revision: str | None = "20261210_0900_usage_effort"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH_ROWS = 1000
_REPOSITORIES = "repositories"
_SOURCES = "work_sources"
_CREDENTIAL_ID = "credential_id"
_SECRET_NAME = "secret_name"
_CREDENTIALS = "credentials"
_SECRETS = "secrets"

#: Each referring table: its foreign key onto ``credentials``, its foreign key onto ``secrets`` before this revision,
#: and whether its ``secret_name`` was required before this revision.
_TABLES: dict[str, tuple[str, str, bool]] = {
    _REPOSITORIES: ("fk_repositories_credentials", "fk_repositories_secrets", True),
    _SOURCES: ("fk_work_sources_credentials", "fk_work_sources_secrets", False),
}

# The tables this revision reads and fills, frozen to the columns it names (``bzh:frozen-revisions``).
_tenants = sa.table("tenants", sa.column("tenant_id", sa.String), sa.column("name", sa.String))
_credentials = sa.table(
    _CREDENTIALS,
    sa.column(_CREDENTIAL_ID, sa.String),
    sa.column("tenant_id", sa.String),
    sa.column(_SECRET_NAME, sa.String),
)
_repositories = sa.table(
    _REPOSITORIES,
    sa.column("repository_id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("slug", sa.String),
    sa.column(_CREDENTIAL_ID, sa.String),
    sa.column(_SECRET_NAME, sa.String),
)
_sources = sa.table(
    _SOURCES,
    sa.column("work_source_id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("slug", sa.String),
    sa.column(_CREDENTIAL_ID, sa.String),
    sa.column(_SECRET_NAME, sa.String),
)


def _columns(bind: sa.Connection, table: str) -> dict[str, bool]:
    """Each column of ``table`` mapped to whether it is nullable."""
    return {str(c["name"]): bool(c["nullable"]) for c in sa.inspect(bind).get_columns(table)}


def _foreign_keys(bind: sa.Connection, table: str) -> set[str]:
    return {str(f["name"]) for f in sa.inspect(bind).get_foreign_keys(table) if f.get("name")}


def _clear_stale_copy(bind: sa.Connection, table: str) -> None:
    """Drop the copy a stopped batch left (SQLite makes it outside the batch's transaction, under Alembic's name)."""
    copy = f"_alembic_tmp_{table}"[:50]
    if sa.inspect(bind).has_table(copy):
        op.drop_table(copy)


def _reflected(bind: sa.Connection, table: str) -> sa.Table:
    """The table as the store holds it, so a copying batch keeps what its own reflection would drop."""
    return sa.Table(table, sa.MetaData(), autoload_with=bind)


def _tenant_names(bind: sa.Connection) -> dict[str, str]:
    return {str(row.tenant_id): str(row.name) for row in bind.execute(sa.select(_tenants.c.tenant_id, _tenants.c.name))}


# --- upgrade ---------------------------------------------------------------------------------------------------------


def _unreferenced(bind: sa.Connection) -> list[str]:
    """Each record whose ``credential_id`` this revision cannot key, as ``tenant …: <kind> <slug> <reason>``."""
    tenant_of = {
        str(row.credential_id): str(row.tenant_id)
        for row in bind.execute(sa.select(_credentials.c.credential_id, _credentials.c.tenant_id))
    }
    names = _tenant_names(bind)
    refused: list[str] = []
    for kind, verb, table in (("repository", "repo", _repositories), ("work source", "source", _sources)):
        rows = bind.execute(
            sa.select(table.c.tenant_id, table.c.slug, table.c.credential_id).order_by(table.c.tenant_id, table.c.slug)
        )
        for row in rows:
            tenant = f"tenant {names.get(row.tenant_id, row.tenant_id)} ({row.tenant_id})"
            if row.credential_id is None:
                reason = "names no credential"
            elif row.credential_id not in tenant_of:
                reason = f"names credential {row.credential_id}, which does not exist"
            elif tenant_of[row.credential_id] != row.tenant_id:
                reason = f"names credential {row.credential_id} of tenant {tenant_of[row.credential_id]}"
            else:
                continue
            refused.append(f"{tenant}: {kind} {row.slug} {reason} (blizzard hub {verb} edit {row.slug} --credential)")
    return refused


def _refuse(bind: sa.Connection) -> None:
    """Refuse — before anything is written — every record naming no credential of its own tenant."""
    refused = _unreferenced(bind)
    if refused:
        raise RuntimeError(
            "these records name no credential of their own tenant, so their credential cannot be required: "
            + "; ".join(refused)
            + " — on the running release, point each record named at a credential of its tenant with the command"
            " shown, then upgrade again"
        )


def _contract(bind: sa.Connection, table: str) -> None:
    """One table: ``secret_name`` and its foreign key dropped, ``credential_id`` required under its foreign key."""
    credential_key, secret_key, _ = _TABLES[table]
    columns = _columns(bind, table)
    keys = _foreign_keys(bind, table)
    held = _SECRET_NAME in columns
    secret_keyed = secret_key in keys
    loose = columns[_CREDENTIAL_ID]
    unkeyed = credential_key not in keys
    if not (held or secret_keyed or loose or unkeyed):
        return
    _clear_stale_copy(bind, table)
    with op.batch_alter_table(table, recreate="auto", copy_from=_reflected(bind, table)) as batch:
        if secret_keyed:
            batch.drop_constraint(secret_key, type_="foreignkey")
        if held:
            batch.drop_column(_SECRET_NAME)
        if loose:
            batch.alter_column(_CREDENTIAL_ID, existing_type=sa.String(), nullable=False)
        if unkeyed:
            batch.create_foreign_key(
                credential_key, _CREDENTIALS, ["tenant_id", _CREDENTIAL_ID], ["tenant_id", _CREDENTIAL_ID]
            )


def _contract_repositories(bind: sa.Connection) -> None:
    _contract(bind, _REPOSITORIES)


def _contract_sources(bind: sa.Connection) -> None:
    _contract(bind, _SOURCES)


#: The upgrade's steps, in order; each inspects first and skips what a stopped run already did.
UPGRADE_STEPS: tuple[Callable[[sa.Connection], None], ...] = (_refuse, _contract_repositories, _contract_sources)


def upgrade() -> None:
    bind = op.get_bind()
    for step in UPGRADE_STEPS:
        step(bind)


# --- downgrade -------------------------------------------------------------------------------------------------------


def _add_secret_names(bind: sa.Connection) -> None:
    for table in _TABLES:
        if _SECRET_NAME not in _columns(bind, table):
            op.add_column(table, sa.Column(_SECRET_NAME, sa.String(), nullable=True))


def _fill(bind: sa.Connection, table: sa.TableClause, key: str) -> None:
    """Every row whose ``secret_name`` is still null takes its credential's, in bounded pages along its key."""
    credential = (_credentials.c.tenant_id == table.c.tenant_id) & (
        _credentials.c.credential_id == table.c.credential_id
    )
    filled = sa.select(_credentials.c.secret_name).where(credential).scalar_subquery()
    page = sa.select(table.c[key]).where(table.c.secret_name.is_(None)).order_by(table.c[key]).limit(_BATCH_ROWS)
    while keys := list(bind.execute(page).scalars()):
        bind.execute(sa.update(table).where(table.c[key].in_(keys)).values({_SECRET_NAME: filled}))


def _restore(bind: sa.Connection, table: str) -> None:
    credential_key, secret_key, required = _TABLES[table]
    columns = _columns(bind, table)
    keys = _foreign_keys(bind, table)
    tighten = required and columns[_SECRET_NAME]
    secret_unkeyed = secret_key not in keys
    loosen = not columns[_CREDENTIAL_ID]
    keyed = credential_key in keys
    if not (tighten or secret_unkeyed or loosen or keyed):
        return
    _clear_stale_copy(bind, table)
    with op.batch_alter_table(table, recreate="auto", copy_from=_reflected(bind, table)) as batch:
        if keyed:
            batch.drop_constraint(credential_key, type_="foreignkey")
        if loosen:
            batch.alter_column(_CREDENTIAL_ID, existing_type=sa.String(), nullable=True)
        if tighten:
            batch.alter_column(_SECRET_NAME, existing_type=sa.String(), nullable=False)
        if secret_unkeyed:
            batch.create_foreign_key(secret_key, _SECRETS, ["tenant_id", _SECRET_NAME], ["tenant_id", "name"])


def downgrade() -> None:
    bind = op.get_bind()
    _add_secret_names(bind)
    _fill(bind, _repositories, "repository_id")
    _fill(bind, _sources, "work_source_id")
    _restore(bind, _REPOSITORIES)
    _restore(bind, _SOURCES)
