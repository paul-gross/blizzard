"""The GitHub App permissions the operator docs list are the ones the hub mints with (unit tier).

``docs/deployment/credentials.md``'s "App permissions" table names, per scope, each permission an installation token is
minted with, its access, and what it is needed for: ``required``, or the capabilities withheld without it. It must equal
``APP_REQUIRED_PERMISSIONS`` and ``APP_OPTIONAL_PERMISSIONS``, so an operator granting what the page says grants what
the hub asks for."""

from __future__ import annotations

import re

from tests.support.repo_files import repo_root
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.forge.internal.github_auth import APP_OPTIONAL_PERMISSIONS, APP_REQUIRED_PERMISSIONS

_DOC = repo_root() / "docs" / "deployment" / "credentials.md"
_HEADING = "### App permissions"
_CELL = re.compile(r"^`([^`]+)`$")
#: What an optional permission withholding no capability is documented as needed for: the check's issue read.
_NO_CAPABILITY = "a work source's check"


def _documented() -> set[tuple[str, str, str, str]]:
    lines = _DOC.read_text(encoding="utf-8").splitlines()
    start = lines.index(_HEADING) + 1
    rows: set[tuple[str, str, str, str]] = set()
    in_table = False
    for line in lines[start:]:
        if line.startswith("#"):
            break
        if not line.startswith("|"):
            if in_table:
                break
            continue
        in_table = True
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells[0] == "Scope" or set(cells[0]) <= {"-"}:
            continue
        scope, permission, access, needed = (_CELL.sub(r"\1", cell) for cell in cells)
        rows.add((scope, permission, access, needed))
    return rows


def _needed_for(capabilities: frozenset[Capability]) -> str:
    """An optional permission's "Needed for" cell: its one capability bare, several each in backticks."""
    if not capabilities:
        return _NO_CAPABILITY
    if len(capabilities) == 1:
        return str(next(iter(capabilities)))
    return ", ".join(f"`{capability}`" for capability in sorted(capabilities))


def _minted() -> set[tuple[str, str, str, str]]:
    rows = {
        (str(scope), permission, access, "required")
        for scope, permissions in APP_REQUIRED_PERMISSIONS.items()
        for permission, access in permissions.items()
    }
    rows |= {
        (str(scope), permission, access, _needed_for(capabilities))
        for scope, permissions in APP_OPTIONAL_PERMISSIONS.items()
        for permission, (access, capabilities) in permissions.items()
    }
    return rows


def test_the_documented_app_permissions_are_the_minted_ones() -> None:
    documented = _documented()

    assert documented, f"{_DOC} has no table under {_HEADING!r}"
    assert documented == _minted()
