"""A dual-mode verb against one host, answering through its routes and from its stopped store."""

# exemplar: bzh:dependency-injection — the carrier's client factory decides which path the verb takes.

from __future__ import annotations

from pathlib import Path

import httpx2

from exemplar.runner.cli.runner_names import runner_names
from tests.support.runner_invariant_specimens import healthy
from tests.support.worker_http import bind_transport
from winter_fleet.runner.host_layout import HostLayout


def _answer(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/api/host/runners":
        return httpx2.Response(200, json={"items": [{"runner_id": "rn_a", "name": "alpha", "state": "serving"}]})
    return httpx2.Response(200, json={})


def test_a_running_host_names_its_runners_through_its_routes(tmp_path: Path) -> None:
    healthy(tmp_path / "host")
    HostLayout(tmp_path / "host").socket_path.touch()

    result = bind_transport(_answer).runner.invoke(runner_names, ["--dir", str(tmp_path / "host")])

    assert result.exit_code == 0, result.output
    assert result.output == "alpha\n"


def test_a_stopped_host_names_its_runners_from_its_store(tmp_path: Path) -> None:
    healthy(tmp_path / "host")

    result = bind_transport(_answer).runner.invoke(runner_names, ["--dir", str(tmp_path / "host")])

    assert result.exit_code == 0, result.output
    assert result.output == "r\n"
