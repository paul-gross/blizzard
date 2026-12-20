"""``blizzard runner chunk history`` (unit tier), mirroring
``tests/unit/runner/cli/test_artifact.py``'s shape: ``httpx2`` stubbed, no live socket. The
route itself (store round-trip, hub forward, 403/404/503) is the component tier's
``tests/component/runner/api/test_chunk_history.py``.
"""

from __future__ import annotations

import json
import re

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.worker_http import bind_stubs
from winter_fleet.runner.cli import runner as runner_group

_ENV = {
    "BLIZZARD_LEASE_ID": "lease_9",
    "BLIZZARD_RUNNER_URL": "http://127.0.0.1:8431/",
    "BLIZZARD_LEASE_TOKEN": "the-lease-token",
}

_HISTORY_TEXT = (
    '[{"kind": "transition", "from_node": "build", "to_node": "review", "choice": "ready", '
    '"epoch": 1, "graph_name": "adv-dwf", "cause": null, "detail": null, '
    '"recorded_at": "2026-07-21T10:00:00+00:00"}]'
)


class _FakeResponse:
    def __init__(self, text: str = "", payload: object | None = None) -> None:
        self.text = text
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self._payload


def _rejecting(detail: dict[str, object]) -> httpx2.Response:
    return httpx2.Response(403, json=detail, request=httpx2.Request("GET", "http://runner.local"))


def test_history_gets_the_lease_scoped_route_with_inherited_identity_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append((url, headers))
        return _FakeResponse(text=_HISTORY_TEXT)

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["chunk", "history"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [
        ("http://127.0.0.1:8431/api/leases/lease_9/history", {"X-Blizzard-Lease-Token": "the-lease-token"})
    ]
    assert result.output.strip() == _HISTORY_TEXT


@pytest.mark.parametrize("detail", ["Tests passed after retry", None])
def test_history_outputs_transition_detail_as_json(detail: str | None) -> None:
    history = json.loads(_HISTORY_TEXT)
    history[0]["detail"] = detail
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(text=json.dumps(history)))

    result = bound.runner.invoke(runner_group, ["chunk", "history"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)[0]["detail"] == detail


def test_history_omits_the_token_header_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append(headers)
        return _FakeResponse(text="[]")

    bound = bind_stubs(get=fake_get)
    env = {k: v for k, v in _ENV.items() if k != "BLIZZARD_LEASE_TOKEN"}
    result = bound.runner.invoke(runner_group, ["chunk", "history"], env=env)

    assert result.exit_code == 0, result.output
    assert calls == [{}]


def test_history_errors_without_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    attempted = False

    def fake_get(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal attempted
        attempted = True
        return _FakeResponse()

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(
        runner_group, ["chunk", "history"], env={"BLIZZARD_LEASE_ID": "", "BLIZZARD_RUNNER_URL": ""}
    )

    assert result.exit_code != 0
    assert "no BLIZZARD_LEASE_ID/BLIZZARD_RUNNER_URL" in result.output
    assert attempted is False


def test_history_surfaces_a_403_as_a_nonzero_exit_with_the_hub_detail() -> None:
    bound = bind_stubs(get=lambda *a, **k: _rejecting({"detail": "presented token does not authorize lease"}))
    result = bound.runner.invoke(runner_group, ["chunk", "history"], env=_ENV)

    assert result.exit_code != 0
    assert "presented token does not authorize lease" in result.output


def test_history_surfaces_a_404_as_a_nonzero_exit() -> None:
    bound = bind_stubs(get=lambda *a, **k: _rejecting({"detail": "no active lease or open takeover for lease_9"}))
    result = bound.runner.invoke(runner_group, ["chunk", "history"], env=_ENV)

    assert result.exit_code != 0
    assert "no active lease or open takeover for lease_9" in result.output


def test_chunk_history_help_names_no_chunk_naming_flag() -> None:
    result = CliRunner().invoke(runner_group, ["chunk", "history", "--help"])

    assert result.exit_code == 0, result.output
    assert "--chunk" not in result.output
    assert "--lease" not in result.output


def test_chunk_group_is_listed_in_top_level_help() -> None:
    """A bare substring check would pass even with the group unregistered — matches
    click's actual `Commands:` listing shape instead."""
    result = CliRunner().invoke(runner_group, ["--help"])

    assert result.exit_code == 0, result.output
    assert re.search(r"^  chunk\s", result.output, re.MULTILINE)


def test_chunk_asks_gets_the_lease_scoped_asks_route(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append((url, headers))
        return _FakeResponse(text="[]")

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["chunk", "asks"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [("http://127.0.0.1:8431/api/leases/lease_9/asks", {"X-Blizzard-Lease-Token": "the-lease-token"})]
    assert result.output.strip() == "[]"


def test_chunk_notes_gets_the_lease_scoped_notes_route(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append((url, headers))
        return _FakeResponse(text="[]")

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["chunk", "notes"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [("http://127.0.0.1:8431/api/leases/lease_9/notes", {"X-Blizzard-Lease-Token": "the-lease-token"})]
    assert result.output.strip() == "[]"
