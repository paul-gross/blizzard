"""A dual-mode verb's running-host path, in a fresh interpreter, loads no store, app, API or composition module and
not the guard over a stopped host's store: it reaches the host through its routes alone."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.host_files import TEST_RUNNER_ID, TEST_WORKSPACE_ID, write_minimal_host
from tests.support.loaded_modules import within
from winter_fleet.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from winter_fleet.runner.cli.env import ENV_RUNNER_DIR
from winter_fleet.runner.host_layout import HostLayout

#: The daemon-client boundary, and the stopped host's guard and composition roots.
_FORBIDDEN = (
    "fastapi",
    "sqlalchemy",
    "winter_fleet.runner.api",
    "winter_fleet.runner.app",
    "winter_fleet.runner.store",
    "winter_fleet.runner.composition",
    "winter_fleet.runner.host_root",
    "winter_fleet.runner.loop_wiring",
    "winter_fleet.runner.runtime",
    "winter_fleet.runner.cli.runtime",
    "winter_fleet.runner.cli.store_guard",
    "winter_fleet.runner.cli.host_command_root",
)

_WORKSPACE: dict[str, object] = {
    "workspace_id": TEST_WORKSPACE_ID,
    "max_environments": 1,
    "revision": 1,
    "settings": {},
}
_SUBSCRIPTION: dict[str, object] = {
    "slug": "plan",
    "name": "Plan",
    "provider": "anthropic",
    "revision": 1,
    "settings": {},
}
_RUNNER: dict[str, object] = {"runner_id": TEST_RUNNER_ID, "name": "runner-local", "state": "running", "served": True}

#: The carrier transport's answers: the first ``(method, path suffix)`` a request matches is answered with its body.
_ROUTES: list[tuple[str, str, dict[str, object]]] = [
    ("GET", "/api/health", {}),
    ("GET", "/api/host/workspaces", {"items": [_WORKSPACE]}),
    ("GET", "/api/host/subscriptions", {"items": [_SUBSCRIPTION]}),
    ("GET", "/api/host/runners", {"items": [_RUNNER]}),
    ("POST", "/api/host/runners", {**_RUNNER, "runner_id": "rn_probe", "name": "probe"}),
    ("POST", f"/runners/{TEST_RUNNER_ID}/retire", {**_RUNNER, "state": "retired"}),
    ("PUT", "/token", {}),
    ("POST", "/ticks", {"started_at": "t0", "finished_at": "t1", "outcome": "completed", "error": None}),
    ("DELETE", "/prompt", {"prompt": ""}),
    ("GET", f"/workspaces/{TEST_WORKSPACE_ID}", _WORKSPACE),
    ("GET", "/subscriptions/plan", _SUBSCRIPTION),
    ("", f"/workspaces/{TEST_WORKSPACE_ID}", {**_WORKSPACE, "revision": 2}),
    ("", f"/workspaces/{TEST_WORKSPACE_ID}/retire", {**_WORKSPACE, "revision": 2}),
    ("", f"/workspaces/{TEST_WORKSPACE_ID}/enable", {**_WORKSPACE, "revision": 2}),
    ("", "/subscriptions/plan", {**_SUBSCRIPTION, "revision": 2}),
    ("", "/subscriptions/plan/retire", {**_SUBSCRIPTION, "revision": 2}),
    ("", "/subscriptions/plan/enable", {**_SUBSCRIPTION, "revision": 2}),
    ("POST", "/api/host/workspaces", _WORKSPACE),
    ("POST", "/api/host/subscriptions", _SUBSCRIPTION),
]

#: Each dual-mode verb, as ``runner`` arguments; the host directory is named through the environment.
_VERBS = [
    ["tick"],
    ["add", "probe", "--project", "probe"],
    ["retire", "--runner", "runner-local"],
    ["token", "set"],
    ["workspace", "list"],
    ["workspace", "get", TEST_WORKSPACE_ID],
    ["workspace", "create", "probe-workspace"],
    ["workspace", "edit", TEST_WORKSPACE_ID, 'prompt="probe"'],
    ["workspace", "retire", TEST_WORKSPACE_ID],
    ["workspace", "enable", TEST_WORKSPACE_ID],
    ["subscription", "list"],
    ["subscription", "get", "plan"],
    ["subscription", "create", "probe-plan", 'name="Probe"', 'provider="anthropic"'],
    ["subscription", "edit", "plan", 'name="Plan B"'],
    ["subscription", "retire", "plan"],
    ["subscription", "enable", "plan"],
    ["prompt", "clear"],
    ["prompt", "clear", "--runner-url", "http://runner"],
    ["prompt", "install", "winter", "--force"],
]

_PROBE = """
import json, sys
import httpx2 as httpx
from click.testing import CliRunner
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.main import blizzard

argv, routes, planted = json.loads(sys.argv[1])

def answer(request):
    path = request.url.path
    for method, suffix, body in routes:
        if (not method or method == request.method) and path.endswith(suffix):
            return httpx.Response(200, json=body)
    return httpx.Response(404, json={"message": f"no route {request.method} {path}"})

def client_factory(**kwargs):
    kwargs.pop("uds", None)
    return httpx.Client(transport=httpx.MockTransport(answer), **kwargs)

if planted:
    __import__(planted)
carrier = CliCollaborators.production()
carrier = CliCollaborators(client_factory, carrier.clock, carrier.wall_clock, carrier.monotonic_clock)
result = CliRunner().invoke(blizzard, argv, obj=carrier, input="probe-token\\n")
print(json.dumps({"exit": result.exit_code, "output": result.output, "modules": sorted(sys.modules)}))
"""


def _host(tmp_path: Path) -> Path:
    root = tmp_path / "host"
    write_minimal_host(root)
    layout = HostLayout(root)
    (root / ".env").write_text(f"{HOST_TOKEN_VARIABLE}=host-token\n")
    layout.data_dir.mkdir(parents=True, exist_ok=True)
    layout.store_path.touch()
    layout.socket_path.touch()
    return root


def _run(argv: list[str], host: Path, *, planted: str = "") -> tuple[int, str, set[str]]:
    """The exit code, output and loaded modules of a ``blizzard`` invocation on ``host`` whose every client reaches
    the carrier transport, in a fresh interpreter, after importing ``planted`` when it names a module."""
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, json.dumps([argv, _ROUTES, planted])],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, ENV_RUNNER_DIR[0]: str(host)},
    )
    answer = json.loads(result.stdout)
    return answer["exit"], answer["output"], set(answer["modules"])


@pytest.mark.parametrize("verb", _VERBS, ids=" ".join)
def test_a_dual_mode_verb_on_a_running_host_loads_no_store_or_composition_module(
    verb: list[str], tmp_path: Path
) -> None:
    code, output, loaded = _run(["runner", *verb], _host(tmp_path))

    assert code == 0, output
    assert "stopped host" not in output
    assert within(loaded, _FORBIDDEN) == []


def test_a_planted_store_import_fails_the_boundary(tmp_path: Path) -> None:
    code, output, loaded = _run(
        ["runner", "workspace", "list"], _host(tmp_path), planted="winter_fleet.runner.store.errors"
    )

    assert code == 0, output
    assert "winter_fleet.runner.store.errors" in within(loaded, _FORBIDDEN)
