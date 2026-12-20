"""Every daemon config key is named by a merge-gating test (unit tier).

The floor, not the proof: naming a key is weaker than pinning its threading
(``tests/unit/runner/test_loop_build.py``), but a *new* key with neither fails here (#276).
"""

from __future__ import annotations

import ast
import dataclasses
import re

import pytest

from tests.support.repo_files import repo_root, scan_test_tree
from winter_fleet.runner.harness.wiring import HARNESS_SECTION_KINDS

_ROOT = repo_root()

#: Test roots a pull request into `master` does not always run: never in CI (`manual`, `winter`), or only when
#: its condition holds (`rehearsal` on a release cut, `store_baseline` on a changed store revision). Every
#: other root backs a required check that runs on every such pull request, so it gates.
_NON_GATING = {"manual", "rehearsal", "store_baseline", "winter"}

#: Every operator-written config dataclass, not just the two roots: a key on a nested
#: block (a legacy `[[work_source]]` the import reads, an `[[auth.oauth.provider]]`) is as droppable as a root one.
_CONFIGS = (
    ("runner/config", "RunnerConfig"),
    ("runner/config", "SubscriptionDeclaration"),
    ("runner/host_config", "HostConfig"),
    ("runner/config", "HostWorkspace"),
    ("runner/config", "ProjectBinding"),
    ("runner/host_config", "RunnerEntry"),
    ("hub/config", "HubConfig"),
    ("hub/domain/config/legacy_keys", "LegacyKeys"),
    ("hub/domain/config/legacy_keys", "WorkSourceConfig"),
    ("hub/config", "OAuthProviderConfig"),
    ("hub/config", "AuthConfig"),
    ("hub/config", "TranscriptCapsConfig"),
    ("hub/domain/observability/egress/config", "EgressConfig"),
    ("foundation/trace_export/config", "TracingConfig"),
)


def _fields(module: str, name: str) -> list[str]:
    source = (_ROOT / "src" / "winter_fleet" / f"{module}.py").read_text()
    node = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ClassDef) and n.name == name)
    return [
        target.id
        for entry in node.body
        if isinstance(entry, ast.AnnAssign) and isinstance(target := entry.target, ast.Name)
        if not target.id.startswith("_")
    ]


def _gating_test_text() -> str:
    tests = _ROOT / "tests"
    return "\n".join(
        path.read_text()
        for path in scan_test_tree(tests, "*.py")
        if path.relative_to(tests).parts[0] not in _NON_GATING
    )


@pytest.mark.parametrize(("module", "name"), _CONFIGS, ids=[name for _, name in _CONFIGS])
def test_every_config_key_is_named_by_a_gating_test(module: str, name: str) -> None:
    gating = _gating_test_text()
    unnamed = [field for field in _fields(module, name) if not re.search(rf"\b{re.escape(field)}\b", gating)]
    assert not unnamed, f"{name} keys no gating-tier test names: {unnamed}"


#: Every declared harness binding's own config section, so a binding added to the catalog is scanned too.
_SECTIONS = {kind.harness_id: kind.default() for kind in HARNESS_SECTION_KINDS}


@pytest.mark.parametrize("harness_id", list(_SECTIONS))
def test_every_harness_section_key_is_named_by_a_gating_test(harness_id: str) -> None:
    gating = _gating_test_text()
    section = _SECTIONS[harness_id]
    assert dataclasses.is_dataclass(section), f"{harness_id}'s section is not a dataclass"
    name = type(section).__name__
    fields = [field.name for field in dataclasses.fields(section) if not field.name.startswith("_")]
    unnamed = [field for field in fields if not re.search(rf"\b{re.escape(field)}\b", gating)]
    assert fields, f"{name} declares no keys"
    assert not unnamed, f"{name} keys no gating-tier test names: {unnamed}"
