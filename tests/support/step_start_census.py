"""The step-start census: every function under ``src/winter_fleet`` that writes a row ending a chunk's visit — a
route release, a movement off its node (a transition, a migration, a restart), a stop, a completion, a deletion, or a grouping away —
and whether it also ends the visit's ``step_starts`` row with ``end_visit``. A write names one of :data:`TABLES` as the
first argument of an ``insert`` call, or in SQL text inserting into it. :data:`EXCLUDED` and :data:`ALLOWED` name what
is left out. ``tests/unit/hub/store/test_step_start_census.py`` is its only reader."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

#: The package root the census walks.
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "winter_fleet"

#: Modules, relative to :data:`SOURCE_ROOT`, left out: the migration tree, whose revisions write history, not visits.
EXCLUDED = ("hub/store/migrations/",)

#: The tables whose every new row ends the chunk's visit.
TABLES = frozenset(
    {
        "route_released",
        "transitions",
        "chunk_migrations",
        "chunk_restarts",
        "chunk_stopped",
        "chunk_completed",
        "chunk_deleted",
        "chunk_grouped",
    }
)

#: ``<module>:<qualified name>`` paths writing one of :data:`TABLES` that owe no ``end_visit`` of their own, each with
#: why: a cross-graph restart's migration half rides in :meth:`ChunkMovementStore.record_restart`, which ends the visit.
ALLOWED: dict[str, str] = {
    "hub/store/internal/chunk_movement_store.py:ChunkMovementStore._repin_by_restart": (
        "the migration half of a restart, written inside record_restart, which ends the visit itself"
    ),
}

_ENDS = "end_visit"
_SQL_WRITE = re.compile(r"\binsert\s+into\s+(\w+)", re.IGNORECASE)


@dataclass(frozen=True)
class VisitEndingWrite:
    """One function writing a visit-ending row: ``where`` is ``<module>:<qualified name>``; ``tables`` what it writes."""

    where: str
    tables: frozenset[str]
    ends_visit: bool


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _own_nodes(function: ast.AST) -> Iterator[ast.AST]:
    """``function``'s nodes, not descending into a nested function or class."""
    stack = list(ast.iter_child_nodes(function))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _written(node: ast.AST) -> set[str]:
    """The census tables ``node`` writes: an ``insert(<table>)``/``insert_rows(<table>, …)`` call, or SQL text."""
    if isinstance(node, ast.Call) and _name(node.func) in ("insert", "insert_rows", "insert_from_select") and node.args:
        table = _name(node.args[0])
        return {table} if table in TABLES else set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {m.lower() for m in _SQL_WRITE.findall(node.value)} & TABLES
    return set()


def _ends(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _name(node.func) == _ENDS


def writes_of(tree: ast.Module, module: str) -> list[VisitEndingWrite]:
    """Every function in ``tree`` (``module`` names it) writing a census table, with whether it ends the visit."""
    found: list[VisitEndingWrite] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qualified = f"{prefix}{child.name}"
                nodes = list(_own_nodes(child))
                tables = frozenset(t for n in nodes for t in _written(n))
                if tables:
                    found.append(VisitEndingWrite(f"{module}:{qualified}", tables, any(_ends(n) for n in nodes)))
                visit(child, f"{qualified}.")

    visit(tree, "")
    return found


def census(root: Path = SOURCE_ROOT) -> list[VisitEndingWrite]:
    """Every visit-ending write under ``root``, outside :data:`EXCLUDED`."""
    writes: list[VisitEndingWrite] = []
    for path in sorted(root.rglob("*.py")):
        module = path.relative_to(root).as_posix()
        if module.startswith(EXCLUDED):
            continue
        writes.extend(writes_of(ast.parse(path.read_text(encoding="utf-8")), module))
    return writes


def unended(writes: list[VisitEndingWrite]) -> list[str]:
    """The writes that leave a live row behind: no ``end_visit`` of their own and not in :data:`ALLOWED`."""
    return [w.where for w in writes if not w.ends_visit and w.where not in ALLOWED]
