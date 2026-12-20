"""``blizzard hub decision list`` and ``resolve`` surface a gate's checks and an override (unit tier, client
stubbed)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import httpx2
import pytest

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group


def _ok(body: object) -> httpx2.Response:
    return httpx2.Response(200, json=body, request=httpx2.Request("GET", "http://hub.test"))


def _decision(checks: Sequence[Mapping[str, object]]) -> dict[str, object]:
    return {
        "decision_id": "dec_1",
        "chunk_id": "ch_1",
        "node_id": "n_build",
        "node_name": "build",
        "epoch": 1,
        "submitted_at": "2026-08-12T09:00:00Z",
        "choices": [{"name": "pass", "description": "it passed"}, {"name": "fail", "description": "it failed"}],
        "check_results": checks,
    }


def test_the_list_summarizes_a_decisions_red_checks() -> None:
    checks = [{"command": "a", "passed": True}, {"command": "b", "passed": False}]
    body = {"decisions": [_decision(checks), {**_decision([]), "decision_id": "dec_2"}]}

    def get(url: str, **_: object) -> httpx2.Response:
        return _ok(body)

    bound = bind_stubs(get=get)

    result = bound.runner.invoke(hub_group, ["decision", "list"])

    assert result.exit_code == 0, result.output
    assert "dec_1  chunk=ch_1  node=build  choices=[pass, fail]  checks=1/2 red" in result.output
    assert "dec_2  chunk=ch_1  node=build  choices=[pass, fail]\n" in result.output


@pytest.mark.parametrize(("overrode", "suffix"), [(True, " — overrode red checks"), (False, "")])
def test_resolve_reports_an_override(overrode: bool, suffix: str) -> None:
    body = {
        "decision_id": "dec_1",
        "choice": "pass",
        "resolved_by": "operator",
        "resolved_at": "2026-08-12T09:00:00Z",
        "overrode_red_checks": overrode,
    }

    def post(url: str, **_: object) -> httpx2.Response:
        return _ok(body)

    bound = bind_stubs(post=post)

    result = bound.runner.invoke(hub_group, ["decision", "resolve", "dec_1", "pass"])

    assert result.exit_code == 0, result.output
    assert f"decision dec_1 resolved: pass (by operator){suffix}\n" in result.output
