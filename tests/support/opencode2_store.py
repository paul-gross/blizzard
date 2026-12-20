"""An OpenCode 2 store seeded with a contract fixture's catalog row, for tests that price a model."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_CONTRACTS = Path(__file__).resolve().parents[2] / "src/winter_fleet/runner/harness/contracts/opencode"

#: Each OpenCode version's catalog fixture and the ``kv`` key that version stores it under.
CATALOG_FIXTURES: dict[str, tuple[Path, str]] = {
    "2.2.6": (_CONTRACTS / "2.2.6/models_catalog_row.json", "models-dev:v2:catalog"),
    "2.4.1": (_CONTRACTS / "2.4.1/models_catalog_row.json", "models-dev:v3:catalog"),
    "2.4.5": (_CONTRACTS / "2.4.5/models_catalog_row.json", "models-dev:v4:catalog"),
}


def seed_store(
    path: Path,
    *,
    body: object | None = None,
    version: str = "2.2.6",
    key: str | None = None,
    raw_value: str | None = None,
) -> Path:
    """An OpenCode 2 store at ``path`` holding ``version``'s fixture catalog row (or ``body`` in its place), under that
    version's key unless ``key`` names another."""
    fixture, version_key = CATALOG_FIXTURES[version]
    row = json.loads(fixture.read_text())
    if body is not None:
        row["body"] = json.dumps(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("create table kv (key text primary key, value text, time_created int, time_updated int)")
    connection.execute(
        "insert into kv values (?, ?, 0, 0)", (key or version_key, json.dumps(row) if raw_value is None else raw_value)
    )
    connection.commit()
    connection.close()
    return path
