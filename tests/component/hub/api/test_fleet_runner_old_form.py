"""The old form a hub below the 0.6 line still serves a runner (component tier): a 0.5 runner's registration response
and its own ``GET /api/fleet/runners/{runner_id}`` read carry each binding's ``agents`` and each declining reason's
``lever``, and parse as the 0.5 release's own models; a 0.6 runner's carry neither.

The 0.5 models are the release's (their deprecated fields are read through ``model_dump``), pinned in
:mod:`tests.support.release_0_5_runner_wire`; both are deleted with the seam."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support import release_0_5_runner_wire as release_0_5
from tests.support.scaffolding import HubHarness, build_hub, seed_runner
from winter_fleet.hub.domain.runners.version_window import VersionWindow

_RUNNER = "r1"
_CAPABILITIES = [{"harness_id": "claude", "default": True}]
_BINDINGS = [{"project": "default", "workspace_id": "w1"}, {"project": "second", "workspace_id": "w1"}]
_DECLINING = [
    {"lever": "floor", "detail": "exhausted", "subscription": "anthropic", "until": "2026-10-22T14:00:00Z"},
    {"lever": "from-a-newer-runner", "detail": "d"},
]


def _hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, hub_version="0.6.0", version_window=VersionWindow(floor="0.5"))
    seed_runner(hub, _RUNNER, register=False)
    return hub


def _register(hub: HubHarness, version: str | None = None, **extra: Any) -> httpx2.Response:
    body: dict[str, Any] = {
        "runner_id": _RUNNER,
        "workspace_id": "w1",
        "capabilities": _CAPABILITIES,
        "bindings": _BINDINGS,
        "declining": _DECLINING,
        **({} if version is None else {"version": version}),
        **extra,
    }
    response = hub.client.post("/api/fleet/runners", json=body)
    assert response.status_code == 201, response.text
    return response


def _own(hub: HubHarness) -> httpx2.Response:
    response = hub.client.get(f"/api/fleet/runners/{_RUNNER}")
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize("version", ["0.5.0", "0.5.7"])
def test_a_0_5_runner_registration_response_parses_as_the_release_model_with_the_shared_agents(
    tmp_path: Path, version: str
) -> None:
    hub = _hub(tmp_path)

    parsed = release_0_5.RunnerRegistrationResponse.model_validate(_register(hub, version, agents=3).json())

    assert [(b["project"], b["agents"]) for b in parsed.model_dump()["bindings"]] == [("default", 3), ("second", 3)]


def test_a_0_5_runner_that_sent_no_agents_reads_zero_on_each_binding(tmp_path: Path) -> None:
    hub = _hub(tmp_path)

    parsed = release_0_5.RunnerRegistrationResponse.model_validate(_register(hub, "0.5.0").json())

    assert [b["agents"] for b in parsed.model_dump()["bindings"]] == [0, 0]


def test_a_0_5_runner_own_read_parses_as_the_release_model_with_the_raw_lever(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    _register(hub, "0.5.0", agents=2)

    parsed = release_0_5.RunnerView.model_validate(_own(hub).json())

    dumped = parsed.model_dump()
    assert [b["agents"] for b in dumped["bindings"]] == [2, 2]
    assert [(d["lever"], d["detail"]) for d in dumped["declining"]] == [
        ("floor", "exhausted"),
        ("from-a-newer-runner", "d"),
    ]


@pytest.mark.parametrize("version", ["0.6.0", "0.6.1.dev3"])
def test_a_runner_at_0_6_is_served_neither_field(tmp_path: Path, version: str | None) -> None:
    hub = _hub(tmp_path)
    extra: dict[str, Any] = {"agents": 3}
    if version is not None:
        extra["version"] = version

    answer = _register(hub, **extra).json()

    for body in (answer, _own(hub).json()):
        assert all("agents" not in b for b in body["bindings"])
    assert all("lever" not in d for d in _own(hub).json()["declining"])


def test_the_operator_registry_serves_neither_field_whatever_version_the_runner_reports(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    _register(hub, "0.5.0", agents=3)

    detail = hub.client.get(f"/api/runners/{_RUNNER}").json()
    listed = next(r for r in hub.client.get("/api/runners").json()["runners"] if r["runner_id"] == _RUNNER)

    for view in (detail, listed):
        assert all("agents" not in b for b in view["bindings"])
        assert all("lever" not in d for d in view["declining"])
        assert [d["lever_kind"] for d in view["declining"]] == ["floor", "from-a-newer-runner"]
