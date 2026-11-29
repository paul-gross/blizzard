"""A daemon-client command over the runner's HTTP boundary."""

# exemplar: bzh:dependency-injection — the carrier's client factory controls the door the command's container built.

from __future__ import annotations

import httpx2

from exemplar.runner.cli.composition import runner
from tests.support.worker_http import bind_transport

_RUNNERS: list[dict[str, object]] = [
    {"runner_id": "rn_a", "name": "alpha", "state": "serving", "served": True, "halted_reasons": []}
]


def _answer(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/api/host/runners":
        return httpx2.Response(200, json={"items": _RUNNERS})
    return httpx2.Response(200, json={"items": []})


def test_leases_reaches_the_named_host_and_closes_its_client() -> None:
    requests: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(str(request.url))
        return _answer(request)

    bound = bind_transport(answer)
    result = bound.runner.invoke(runner, ["leases", "--runner-url", "http://host"])

    assert result.exit_code == 0, result.output
    assert requests == ["http://host/api/host/runners", "http://host/runners/rn_a/api/leases"]
    assert [client.is_closed for client in bound.built] == [True]


def test_leases_names_the_host_it_could_not_reach() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("nobody home", request=request)

    bound = bind_transport(answer)
    result = bound.runner.invoke(runner, ["leases", "--runner-url", "http://host"])

    assert result.exit_code == 1
    assert "leases: could not reach the runner at http://host" in result.output
