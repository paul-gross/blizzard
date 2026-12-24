"""The membership-write census: every function under ``src/winter_fleet`` that writes a membership — names the
``membership_facts`` table, or calls ``record`` on a membership repository however reached — and whether it writes a
grant (calls ``record_membership``, or ``record``/``revoke_all`` on a grants repository). The membership adapter and
the migration tree are left out, :data:`ALLOWED` names paths that need no grant; a module-level reference to the
table counts as a path of its own. ``tests/unit/hub/auth/test_membership_write_census.py`` is its only reader."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

#: The package root the census walks.
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "winter_fleet"

#: Modules, relative to :data:`SOURCE_ROOT`, left out: the membership adapter, and the migration tree.
EXCLUDED = ("hub/auth/internal/membership_repository.py", "hub/store/migrations/")

#: Paths naming ``membership_facts`` that owe no grant: the table's declaration, and a completed tenant deletion.
ALLOWED = frozenset(
    {"hub/store/schema.py:<module>", "hub/store/internal/tenant_teardown_store.py:TenantTeardownStore.complete"}
)

_TABLE = "membership_facts"
_REPOSITORY = "MembershipRepository"
_WRITES_BOTH = "record_membership"


@dataclass(frozen=True)
class MembershipPath:
    """One function writing a membership: ``where`` is ``<module>:<qualified name>``."""

    where: str
    writes_grant: bool


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _own_nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node of ``body`` outside nested functions and classes, which are entries of their own."""
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


class _Scope:
    """What one body writes, with local names bound to a membership repository resolved."""

    def __init__(self, body: list[ast.stmt]) -> None:
        nodes = list(_own_nodes(body))
        self.repositories: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.Assign) and self._is_repository(node.value):
                self.repositories.update(_name(t) or "" for t in node.targets)
        self.membership = self.grant = False
        for node in nodes:
            self._judge(node)

    def _is_repository(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Call):
            return _name(node.func) == _REPOSITORY
        name = _name(node)
        return name is not None and (name.endswith("memberships") or name in self.repositories)

    def _judge(self, node: ast.AST) -> None:
        if _name(node) == _TABLE:
            self.membership = True
        if not isinstance(node, ast.Call):
            return
        callee = _name(node.func)
        if callee == _WRITES_BOTH:
            self.membership = self.grant = True
        elif isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if callee == "record" and self._is_repository(owner):
                self.membership = True
            elif callee in ("record", "revoke_all") and "grants" in _owner_text(owner):
                self.grant = True


def _owner_text(owner: ast.expr) -> str:
    if isinstance(owner, ast.Call):
        owner = owner.func
    return _name(owner) or ""


def _functions(tree: ast.AST, prefix: str = "") -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            yield from _functions(node, f"{prefix}{node.name}.")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield f"{prefix}{node.name}", node
            yield from _functions(node, f"{prefix}{node.name}.")


def membership_paths(source: str, module: str) -> list[MembershipPath]:
    """Every function of ``source`` — the text of ``module`` — that writes a membership, and its module level."""
    tree = ast.parse(source)
    paths: list[MembershipPath] = []
    top = _Scope(tree.body)
    if top.membership:
        paths.append(MembershipPath(f"{module}:<module>", top.grant))
    for name, function in _functions(tree):
        scope = _Scope(function.body)
        if scope.membership:
            paths.append(MembershipPath(f"{module}:{name}", scope.grant))
    return paths


def census(root: Path = SOURCE_ROOT) -> list[MembershipPath]:
    """Every membership-writing path under ``root`` not in :data:`ALLOWED`, by module and name."""
    paths: list[MembershipPath] = []
    for file in sorted(root.rglob("*.py")):
        module = file.relative_to(root).as_posix()
        if any(module.startswith(excluded) for excluded in EXCLUDED):
            continue
        paths.extend(p for p in membership_paths(file.read_text(encoding="utf-8"), module) if p.where not in ALLOWED)
    return paths
