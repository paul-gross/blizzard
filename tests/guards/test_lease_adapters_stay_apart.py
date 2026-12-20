"""No lease adapter writes the transcript ledger, its outbound lane, or the asks area's park resumes: the domain
composes those writes with the lease write in one unit."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_INTERNAL = repo_root() / "src" / "winter_fleet" / "runner" / "store" / "internal"
_FOREIGN_TABLES = frozenset({"transcript_segments", "transcript_outbound_buffer", "park_resumes"})
#: Statement builders whose first argument is the table written.
_STATEMENT_WRITES = frozenset({"insert", "update", "delete"})
#: The shared sequence seam's writers, whose third positional argument is the table written.
_SEAM_WRITES = frozenset({"insert_outbox_row", "insert_outbox_rows", "insert_fact_row"})


def _lease_adapters() -> list[Path]:
    return sorted(_INTERNAL.glob("lease_*_store.py"))


def _called_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _written_table(call: ast.Call) -> str | None:
    name = _called_name(call)
    if name in _STATEMENT_WRITES and call.args:
        target = call.args[0]
    elif name in _SEAM_WRITES and len(call.args) >= 3:
        target = call.args[2]
    else:
        return None
    return target.id if isinstance(target, ast.Name) else None


def foreign_writes(source: str) -> list[tuple[int, str]]:
    """Each ``(line, table)`` at which ``source`` writes one of the tables a lease adapter leaves to other areas."""
    return [
        (node.lineno, table)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and (table := _written_table(node)) in _FOREIGN_TABLES
    ]


def test_the_lease_adapters_are_found():
    names = {path.name for path in _lease_adapters()}
    assert {"lease_liveness_store.py", "lease_record_store.py"} <= names


@pytest.mark.parametrize("adapter", _lease_adapters(), ids=lambda path: path.name)
def test_no_lease_adapter_writes_another_areas_transcript_or_park_resume_table(adapter: Path):
    assert foreign_writes(adapter.read_text()) == []


@pytest.mark.parametrize(
    "statement",
    [
        "conn.execute(store.insert(transcript_segments).values())",
        "conn.execute(self._store.update(transcript_segments))",
        "conn.execute(store.delete(park_resumes))",
        "insert_outbox_row(store, conn, transcript_outbound_buffer, final=True)",
    ],
)
def test_the_guard_sees_each_write_shape(statement: str):
    assert foreign_writes(statement) != []


def test_the_guard_passes_a_read_of_a_foreign_table():
    assert foreign_writes("conn.execute(store.select(park_resumes).where(park_resumes.c.lease_id == x))") == []
