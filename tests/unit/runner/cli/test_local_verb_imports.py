"""A selected local verb, in a fresh interpreter, builds its own command graph and loads none of its siblings' areas."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support.loaded_modules import within

_NOWHERE = ["--dir", "/nonexistent-blizzard-test-runner"]

#: Each local family area's wiring, by the verbs that compose it.
_PROMPTS = "winter_fleet.runner.harness.workspace_prompts_wiring"
_PROCESS = "winter_fleet.runner.process.wiring"
_SERVICE = "winter_fleet.runner.harness.opencode_v2.wiring"
_LOOPBACK = "winter_fleet.runner.harness.opencode.compatibility.wiring"
_SAMPLING = "winter_fleet.runner.subscriptions.wiring"
_AREAS = {_PROMPTS, _PROCESS, _SERVICE, _LOOPBACK, _SAMPLING}

#: What no local verb loads: a store stack, the host command root, the runner's composition, or a worker's graph.
_FORBIDDEN = (
    "sqlalchemy",
    "winter_fleet.runner.store",
    "winter_fleet.runner.composition",
    "winter_fleet.runner.host_root",
    "winter_fleet.runner.cli.host_command_root",
    "winter_fleet.runner.cli.wiring",
    "winter_fleet.runner.cli.opencode_drive",
)


def _run(arguments: list[str], environ: dict[str, str] | None = None) -> dict[str, Any]:
    code = """
import json, sys
from click.testing import CliRunner
from winter_fleet.cli import command_root
from winter_fleet.cli.main import services

builds = []
original = command_root.build_container
def build(*args, **kwargs):
    builds.append(kwargs.get("owner"))
    return original(*args, **kwargs)
command_root.build_container = build
result = CliRunner().invoke(services, ["runner", *json.loads(sys.argv[1])])
print(json.dumps({"builds": builds, "modules": sorted(sys.modules), "output": result.output,
                  "exit_code": result.exit_code}))
"""
    env = {**os.environ, **(environ or {})}
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(arguments)], capture_output=True, text=True, check=True, env=env
    )
    return json.loads(result.stdout)


def _loaded_areas(modules: set[str]) -> set[str]:
    return modules & _AREAS


@pytest.mark.parametrize(
    ("arguments", "areas"),
    [
        (["prompt", "list"], {_PROMPTS}),
        (["prompt", "get", "no-such-sample"], {_PROMPTS}),
        (["harness", "status", *_NOWHERE], {_PROCESS}),
        (["external-usage", "probe", *_NOWHERE], {_SAMPLING}),
    ],
    ids=["prompt list", "prompt get", "harness status", "external-usage probe"],
)
def test_a_local_verb_composes_only_its_own_areas(arguments: list[str], areas: set[str]) -> None:
    result = _run(arguments)
    modules = set(result["modules"])

    assert result["builds"] == [f"winter-fleet runner {' '.join(arguments[:2])}"], result
    assert within(modules, _FORBIDDEN) == [], result
    assert _loaded_areas(modules) == areas, result


def test_prompt_list_loads_no_store_stack() -> None:
    modules = set(_run(["prompt", "list"])["modules"])

    assert within(modules, ("sqlalchemy", "winter_fleet.runner.store", "winter_fleet.runner.cli.prompt_stopped")) == []


def test_external_usage_probe_loads_no_opencode_module() -> None:
    modules = set(_run(["external-usage", "probe", *_NOWHERE])["modules"])
    opencode = {m for m in modules if ".opencode" in m}

    # The host config's harness sections name OpenCode's section; nothing of its verbs, transports or proofs loads.
    assert opencode <= {
        "winter_fleet.runner.harness.opencode",
        "winter_fleet.runner.harness.opencode.plugin",
        "winter_fleet.runner.harness.opencode.section",
    }, opencode
    assert "winter_fleet.runner.cli.children" not in modules


def _opencode_home(tmp_path: Path) -> dict[str, str]:
    state = tmp_path / "state"
    state.mkdir()
    return {"HOME": str(tmp_path), "XDG_STATE_HOME": str(state)}


def test_opencode_attend_loads_no_compatibility_wiring_or_proof(tmp_path: Path) -> None:
    result = _run(["opencode", "attend", "ses_test"], _opencode_home(tmp_path))
    modules = set(result["modules"])

    assert result["exit_code"] == 1, result
    assert "no OpenCode service holds the session" in result["output"], result
    assert result["builds"] == ["winter-fleet runner opencode attend"], result
    assert within(modules, _FORBIDDEN) == [], result
    assert _loaded_areas(modules) == {_SERVICE}, result
    assert (
        within(modules, ("winter_fleet.runner.harness.opencode.compatibility", "winter_fleet.runner.cli.opencode"))
        == []
    )


def test_opencode_compatibility_loads_no_attend_module(tmp_path: Path) -> None:
    marker = tmp_path / "version-called"
    binary = tmp_path / "opencode"
    binary.write_text(f"#!/bin/sh\nprintf called > '{marker}'\necho 999.0.0\n")
    binary.chmod(0o755)
    arguments = [
        "opencode",
        "compatibility",
        "--binary",
        str(binary),
        "--model",
        "test/model",
        "--variant",
        "test",
        "--evidence-dir",
        str(tmp_path / "evidence"),
        "--live-provider",
    ]

    result = _run(arguments, _opencode_home(tmp_path))
    modules = set(result["modules"])

    assert result["exit_code"] == 1, result
    assert "outside every admitted range" in result["output"], result
    assert marker.read_text() == "called"
    assert result["builds"] == ["winter-fleet runner opencode compatibility"], result
    assert within(modules, _FORBIDDEN) == [], result
    assert _loaded_areas(modules) == {_PROCESS, _SERVICE, _LOOPBACK}, result
    assert (
        within(modules, ("winter_fleet.runner.cli.opencode_attend", "winter_fleet.runner.harness.opencode_v2.attend"))
        == []
    )


def test_the_boundary_catches_a_planted_sibling_area() -> None:
    assert _loaded_areas({_PROMPTS, _SAMPLING, "winter_fleet.cli.wiring"}) == {_PROMPTS, _SAMPLING}
    assert within({"winter_fleet.runner.store.internal.db"}, _FORBIDDEN) == ["winter_fleet.runner.store.internal.db"]
