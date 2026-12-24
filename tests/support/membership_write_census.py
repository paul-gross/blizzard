"""The membership-write census — every function under ``src/winter_fleet`` that writes a membership fact, and whether
it writes the grant beside it.

A function writes a membership when it calls ``record`` on a ``memberships`` repository, inserts into
``membership_facts``, or calls :func:`~winter_fleet.hub.auth.memberships.record_membership`. It writes a grant when it
calls ``record_membership`` — which writes both — or calls ``record`` or ``revoke_all`` on a ``grants`` repository.
The membership repository's own adapter is the write itself, not a path to it, and the migration tree writes through
neither, so both are left out. ``tests/unit/hub/auth/test_membership_write_census.py`` is its only reader."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

#: The package root the census walks.
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "winter_fleet"

#: Modules, relative to :data:`SOURCE_ROOT`, left out: the membership adapter, and the migration tree.
EXCLUDED = ("hub/auth/internal/membership_repository.py", "hub/store/migrations/")

_WRITES_BOTH = "record_membership"


@dataclass(frozen=True)
class MembershipPath:
    """One function writing a membership: ``where`` is ``<module>:<qualified name>``."""

    where: str
    writes_grant: bool


def _receiver(func: ast.expr) -> str | None:
    """The last name of the object a method call is made on — ``memberships`` for ``writes.memberships.record``."""
    if not isinstance(func, ast.Attribute):
        return None
    owner = func.value
    if isinstance(owner, ast.Attribute):
        return owner.attr
    if isinstance(owner, ast.Name):
        return owner.id
    if isinstance(owner, ast.Call):
        return _callee(owner.func)
    return None


def _callee(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _names_membership_facts(call: ast.Call) -> bool:
    return any(
        isinstance(n, ast.Attribute | ast.Name) and _callee(n) == "membership_facts"
        for a in call.args
        for n in ast.walk(a)
    )


def _writes_membership(call: ast.Call, callee: str | None, receiver: str | None) -> bool:
    repository = callee == "record" and receiver is not None and receiver.endswith("memberships")
    return repository or (callee == "insert" and _names_membership_facts(call))


def _writes(body: list[ast.stmt]) -> tuple[bool, bool]:
    """Whether the statements write a membership, and whether they write a grant — nested functions left to their own
    entries."""
    membership = grant = False
    for node in _own_nodes(body):
        if not isinstance(node, ast.Call):
            continue
        callee, receiver = _callee(node.func), _receiver(node.func)
        if callee == _WRITES_BOTH:
            membership = grant = True
        elif _writes_membership(node, callee, receiver):
            membership = True
        elif callee in ("record", "revoke_all") and receiver is not None and "grants" in receiver:
            grant = True
    return membership, grant


def _own_nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _functions(tree: ast.AST, prefix: str = "") -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            yield from _functions(node, f"{prefix}{node.name}.")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield f"{prefix}{node.name}", node
            yield from _functions(node, f"{prefix}{node.name}.")


def membership_paths(source: str, module: str) -> list[MembershipPath]:
    """Every function of ``source`` — the text of ``module`` — that writes a membership."""
    paths: list[MembershipPath] = []
    for name, function in _functions(ast.parse(source)):
        membership, grant = _writes(function.body)
        if membership:
            paths.append(MembershipPath(f"{module}:{name}", grant))
    return paths


def census(root: Path = SOURCE_ROOT) -> list[MembershipPath]:
    """Every membership-writing function under ``root``, by module and name."""
    paths: list[MembershipPath] = []
    for file in sorted(root.rglob("*.py")):
        module = file.relative_to(root).as_posix()
        if any(module.startswith(excluded) for excluded in EXCLUDED):
            continue
        paths.extend(membership_paths(file.read_text(encoding="utf-8"), module))
    return paths
