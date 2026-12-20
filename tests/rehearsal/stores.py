"""What the rehearsal reads from a store: the baseline's contract, seeded rows over its columns, and a reflection.

Reads only — rows are seeded by the mock-data CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from tests.rehearsal.comparison import Rows
from winter_fleet.tools.compat.git import Repository
from winter_fleet.tools.store_contract import document_from_engine


def baseline_contract(repo: Path, tag: str, store: str) -> dict[str, Any]:
    """``contracts/store/<store>.json`` as the baseline tag holds it."""
    text = Repository(repo).show(tag, f"contracts/store/{store}.json")
    assert text is not None, f"{tag} has no contracts/store/{store}.json, so it has no store baseline"
    return json.loads(text)


def baseline_openapi(repo: Path, tag: str) -> dict[str, Any]:
    text = Repository(repo).show(tag, "openapi/hub.openapi.json")
    assert text is not None, f"{tag} has no openapi/hub.openapi.json"
    return json.loads(text)


def read_rows(url: str, contract: dict[str, Any]) -> Rows:
    """Every row of every table ``contract`` declares, keyed by primary key, over the contract's columns present."""
    engine = sa.create_engine(url)
    try:
        present = set(sa.inspect(engine).get_table_names())
        rows: Rows = {}
        with engine.connect() as connection:
            for table, declared in contract["tables"].items():
                if table not in present:
                    continue
                live = {column["name"] for column in sa.inspect(engine).get_columns(table)}
                columns = sorted(name for name in declared["columns"] if name in live)
                key = declared["primary_key"] or columns
                selected = sa.select(*(sa.column(name, sa.types.NullType()) for name in columns)).select_from(
                    sa.table(table)
                )
                rows[table] = {
                    repr(tuple(row[k] for k in key)): {name: repr(row[name]) for name in columns}
                    for row in connection.execute(selected).mappings()
                }
        return rows
    finally:
        engine.dispose()


def seeded_only(rows: Rows) -> Rows:
    """The tables a seed actually wrote a row to."""
    return {table: values for table, values in rows.items() if values}


def reflect(url: str, store: str) -> dict[str, Any]:
    """The store document a live store's reflection yields, at its applied revision."""
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            applied = connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
        return document_from_engine(store, engine, applied)
    finally:
        engine.dispose()
