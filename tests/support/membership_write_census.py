"""The membership-write census: every function under ``src/winter_fleet`` that writes a membership, and whether every
branch that does also writes a grant. A membership write names ``membership_facts`` (or SQL text writing it), or
touches ``record`` on a membership repository — one reached by a name holding ``membership``, a ``MembershipRepository``
call, or a parameter, local, or ``self`` attribute annotated with a ``Membership…Repository`` type; a grant is
``record_membership`` or ``record``/``revoke_all`` on a grants repository. :data:`EXCLUDED` and :data:`ALLOWED` name
what is left out. ``tests/unit/hub/auth/test_membership_write_census.py`` is its only reader."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

#: The package root the census walks.
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "winter_fleet"

#: Modules, relative to :data:`SOURCE_ROOT`, left out: the membership adapter, and the migration tree.
EXCLUDED = ("hub/auth/internal/membership_repository.py", "hub/store/migrations/")

#: Paths naming ``membership_facts`` that owe no grant: the table's declaration, and a completed tenant deletion.
ALLOWED = frozenset(
    {"hub/store/schema.py:<module>", "hub/store/internal/tenant_teardown_store.py:TenantTeardownStore.complete"}
)

_TABLE = "membership_facts"
_WRITES_BOTH = "record_membership"
_REPOSITORY_TYPE = re.compile(r"Membership\w*Repository")
_SQL_WRITE = re.compile(r"\b(insert\s+into|update|delete\s+from)\s+membership_facts\b", re.IGNORECASE)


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


def _typed(annotation: ast.expr | None) -> bool:
    return annotation is not None and bool(_REPOSITORY_TYPE.search(ast.unparse(annotation)))


def _shallow(node: ast.AST) -> Iterator[ast.AST]:
    """``node`` and its descendants, stopping at nested functions, classes and statement lists of its own."""
    stack: list[ast.AST] = [node]
    while stack:
        current = stack.pop()
        if current is not node and isinstance(current, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        yield current
        for field, value in ast.iter_fields(current):
            if current is node and field in ("body", "orelse", "finalbody", "handlers", "cases"):
                continue
            children: list[object] = list(cast("list[object]", value)) if isinstance(value, list) else [value]
            stack.extend(child for child in children if isinstance(child, ast.AST))


class _Judge:
    """What a function's statements write, with names and ``self`` attributes bound to a membership repository."""

    def __init__(self, nodes: Sequence[ast.AST], typed_attributes: frozenset[str]) -> None:
        self.attributes = typed_attributes
        self.locals: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.arg) and _typed(node.annotation):
                self.locals.add(node.arg)
            elif isinstance(node, ast.AnnAssign) and _typed(node.annotation) and isinstance(node.target, ast.Name):
                self.locals.add(node.target.id)
        for node in nodes:
            if isinstance(node, ast.Assign) and self._repository(node.value):
                self.locals.update(n for t in node.targets if (n := _name(t)) is not None)

    def _repository(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Call):
            return bool(_REPOSITORY_TYPE.search(_name(node.func) or ""))
        name = _name(node)
        if name is None:
            return False
        if isinstance(node, ast.Attribute) and name in self.attributes:
            return True
        return "membership" in name.lower() or name in self.locals

    def _writes_membership(self, node: ast.AST) -> bool:
        if _name(node) == _TABLE:
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return bool(_SQL_WRITE.search(node.value))
        return isinstance(node, ast.Attribute) and node.attr == "record" and self._repository(node.value)

    def writes(self, node: ast.AST) -> tuple[bool, bool]:
        """Whether ``node``, shallowly, writes a membership, and whether it writes a grant."""
        membership = grant = False
        for each in _shallow(node):
            membership = membership or self._writes_membership(each)
            if isinstance(each, ast.Call):
                callee = _name(each.func)
                if callee == _WRITES_BOTH:
                    membership = grant = True
                elif isinstance(each.func, ast.Attribute) and callee in ("record", "revoke_all"):
                    owner = each.func.value
                    if "grants" in (_name(owner.func if isinstance(owner, ast.Call) else owner) or ""):
                        grant = True
        return membership, grant


def _block(statements: Sequence[ast.stmt], judge: _Judge) -> tuple[bool, bool, bool]:
    """``(writes a membership, surely writes a grant, has a membership write no grant on its path covers)``."""
    membership = grant = unsafe = False
    for statement in statements:
        m, g, u = _statement(statement, judge)
        membership, grant, unsafe = membership or m, grant or g, unsafe or u
    return membership, grant, unsafe and not grant


def _statement(statement: ast.stmt, judge: _Judge) -> tuple[bool, bool, bool]:
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return False, False, False
    m, g = judge.writes(statement)
    own_m, own_g = m, g
    branches: list[Sequence[ast.stmt]] = []
    sequential: list[ast.stmt] = []
    match statement:
        case ast.If() | ast.For() | ast.AsyncFor() | ast.While():
            branches = [statement.body, statement.orelse]
        case ast.With() | ast.AsyncWith():
            sequential = statement.body
        case ast.Try() | ast.TryStar():
            sequential = [*statement.body, *statement.orelse, *statement.finalbody]
            branches = [h.body for h in statement.handlers]
        case ast.Match():
            branches = [case.body for case in statement.cases]
        case _:
            pass
    if sequential:
        sm, sg, su = _block(sequential, judge)
        m, g, unsafe = m or sm, g or sg, su
    else:
        unsafe = False
    if branches:
        results = [_block(branch, judge) for branch in branches]
        m = m or any(r[0] for r in results)
        g = g or all(r[1] for r in results)
        unsafe = unsafe or any(r[2] for r in results)
    unsafe = unsafe or (own_m and not own_g)
    return m, g, unsafe and not g


def _typed_attributes(cls: ast.ClassDef) -> frozenset[str]:
    """The ``self`` attributes and class fields of ``cls`` annotated, or assigned from a parameter annotated, with a
    membership repository type."""
    found: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.AnnAssign) and _typed(node.annotation):
            target = node.target
            if isinstance(target, ast.Attribute | ast.Name):
                found.add(_name(target) or "")
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            typed = {a.arg for a in node.args.args + node.args.kwonlyargs if _typed(a.annotation)}
            for each in ast.walk(node):
                if isinstance(each, ast.Assign) and isinstance(each.value, ast.Name) and each.value.id in typed:
                    found.update(n for t in each.targets if isinstance(t, ast.Attribute) and (n := t.attr))
    return frozenset(found)


def _functions(
    tree: ast.AST, prefix: str = "", attributes: frozenset[str] = frozenset()
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, frozenset[str]]]:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            yield from _functions(node, f"{prefix}{node.name}.", _typed_attributes(node))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield f"{prefix}{node.name}", node, attributes
            yield from _functions(node, f"{prefix}{node.name}.", attributes)


def membership_paths(source: str, module: str) -> list[MembershipPath]:
    """Every function of ``source`` — the text of ``module`` — that writes a membership, and its module level."""
    tree = ast.parse(source)
    paths: list[MembershipPath] = []
    top = [s for s in tree.body if not isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)]
    m, _, unsafe = _block(top, _Judge(top, frozenset()))
    if m:
        paths.append(MembershipPath(f"{module}:<module>", not unsafe))
    for name, function, attributes in _functions(tree):
        judge = _Judge([*ast.walk(function.args), *ast.walk(function)], attributes)
        m, _, unsafe = _block(function.body, judge)
        if m:
            paths.append(MembershipPath(f"{module}:{name}", not unsafe))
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
