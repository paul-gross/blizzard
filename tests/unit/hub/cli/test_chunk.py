"""``blizzard hub chunk migrate`` / ``restart`` / ``set`` / ``get`` (unit tier) — pure
clients of ``PATCH``/``GET /api/chunks/{id}``, driven here with the client stubbed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TypedDict, Unpack

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.wire.chunk import (
    DEPENDENCY_WOULD_CLOSE_CYCLE,
    DEPENDENT_NOT_EDITABLE,
    NO_STANDING_DEPENDENCY,
    PREREQUISITE_EPHEMERAL,
    ChunkDetail,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://hub.test")
            raise httpx2.HTTPStatusError(
                "error", request=request, response=httpx2.Response(self.status_code, request=request)
            )


def _cost(
    cost_usd: float = 0.0, *, cost_partial: bool = False, estimated_cost_usd: float | None = None
) -> dict[str, object]:
    """A chunk's whole usage total as the hub serves it."""
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_create_tokens": 0,
        "cost_usd": cost_usd,
        "cost_partial": cost_partial,
        "estimated_cost_usd": estimated_cost_usd,
    }


def _patch_response(chunk_id: str, intended_migration: object | None) -> _FakeResponse:
    return _FakeResponse(
        202,
        {
            "chunk_id": chunk_id,
            "graph_id": "gr_1",
            "default_model": ["blizzard:basic"],
            "default_effort": "medium",
            "intended_migration": intended_migration,
        },
    )


def test_migrate_forced_sends_to_graph_and_node() -> None:
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _patch_response("ch_1", {"mode": "forced", "graph_id": "gr_2", "graph_name": "beta", "node_name": "n2"})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(
        hub_group,
        ["chunk", "migrate", "ch_1", "--to-graph", "beta", "--node", "n2"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("http://hub.local:8421/api/chunks/ch_1", {"intended_migration": {"to_graph": "beta", "node": "n2"}})
    ]
    assert "beta" in result.output
    assert "n2" in result.output


def test_migrate_auto_omits_node() -> None:
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _patch_response("ch_1", {"mode": "auto", "graph_id": "gr_2", "graph_name": "beta", "node_name": None})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--to-graph", "beta"])

    assert result.exit_code == 0, result.output
    assert calls == [("http://127.0.0.1:8421/api/chunks/ch_1", {"intended_migration": {"to_graph": "beta"}})]
    assert "auto-migrate" in result.output
    assert "beta" in result.output


def test_migrate_cancel_sends_null_intent() -> None:
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _patch_response("ch_1", None)

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--cancel"])

    assert result.exit_code == 0, result.output
    assert calls == [("http://127.0.0.1:8421/api/chunks/ch_1", {"intended_migration": None})]
    assert "cleared" in result.output


def test_migrate_cancel_conflicts_with_to_graph() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        raise AssertionError("must not call the API when the flags conflict")

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--cancel", "--to-graph", "beta"])

    assert result.exit_code != 0
    assert "--cancel" in result.output


def test_migrate_cancel_conflicts_with_node() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        raise AssertionError("must not call the API when the flags conflict")

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--cancel", "--node", "n2"])

    assert result.exit_code != 0
    assert "--cancel" in result.output


def test_migrate_without_to_graph_or_cancel_is_refused() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        raise AssertionError("must not call the API without --to-graph or --cancel")

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1"])

    assert result.exit_code != 0
    assert "--to-graph" in result.output


def test_migrate_maps_409_to_the_server_detail() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "chunk is already pinned to graph gr_2"})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--to-graph", "beta"])

    assert result.exit_code != 0
    assert "already pinned to graph gr_2" in result.output


def test_migrate_maps_422_to_the_server_detail() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(422, {"detail": "node must not be blank"})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--to-graph", "beta", "--node", " "])

    assert result.exit_code != 0
    assert "node must not be blank" in result.output


def test_migrate_maps_404_to_the_server_detail() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(404, {"detail": "unknown chunk ch_ghost"})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_ghost", "--to-graph", "beta"])

    assert result.exit_code != 0
    assert "unknown chunk ch_ghost" in result.output


def test_migrate_json_prints_the_raw_response_body() -> None:
    payload = {
        "chunk_id": "ch_1",
        "graph_id": "gr_1",
        "default_model": ["blizzard:basic"],
        "default_effort": "medium",
        "intended_migration": {"mode": "auto", "graph_id": "gr_2", "graph_name": "beta", "node_name": None},
    }

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(202, payload)

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "migrate", "ch_1", "--to-graph", "beta", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == payload


# `chunk restart` (#370, #371) — an event, not the standing intent `migrate` records.
# --------------------------------------------------------------------------- #


def _summary(chunk_id: str, node_name: str) -> _FakeResponse:
    return _FakeResponse(
        202,
        {
            "chunk_id": chunk_id,
            "graph_id": "gr_1",
            "status": "running",
            "current_node_id": "nd_1",
            "current_node_name": node_name,
        },
    )


def test_restart_without_a_node_posts_a_null_target() -> None:
    """The common case — restart this step on clean context; the hub resolves the node."""
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _summary("ch_1", "build")

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "restart", "ch_1"], env={"BZ_HUB_URL": "http://hub.local:8421"})

    assert result.exit_code == 0, result.output
    posted = ("http://hub.local:8421/api/chunks/ch_1/restart", {"node": None, "to_graph": None})
    assert calls == [posted]
    assert "build" in result.output


def test_restart_sends_the_named_node() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _summary("ch_1", "plan")

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "restart", "ch_1", "--node", "plan"])

    assert result.exit_code == 0, result.output
    assert calls[0][1] == {"node": "plan", "to_graph": None}


def test_restart_sends_the_cross_graph_target_and_names_it_back() -> None:
    """`--to-graph` is the eager move `migrate` only ever schedules (#371)."""
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _summary("ch_1", "build")

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "restart", "ch_1", "--to-graph", "beta"])

    assert result.exit_code == 0, result.output
    assert calls[0][1] == {"node": None, "to_graph": "beta"}
    assert "beta" in result.output


def test_restart_maps_409_to_the_server_detail() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "node 'deploy' does not exist on graph gr_1"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "restart", "ch_1", "--node", "deploy"])

    assert result.exit_code != 0
    assert "does not exist on graph gr_1" in result.output


# `chunk set --default-model/--default-effort` — the CLI-only surface.
# --------------------------------------------------------------------------- #


def test_set_environment_demand_and_refuse_out_of_range() -> None:
    calls: list[object] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append(json)
        return _FakeResponse(202, {"chunk_id": "ch_1", "graph_id": "gr_1", "environments_wanted": 3})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "set", "ch_1", "--environments-wanted", "3"])
    assert result.exit_code == 0, result.output
    assert calls == [{"environments_wanted": 3}]
    assert "environments wanted → 3" in result.output
    result = bound.runner.invoke(hub_group, ["chunk", "set", "ch_1", "--environments-wanted", "0"])
    assert result.exit_code != 0
    result = bound.runner.invoke(hub_group, ["chunk", "set", "ch_1", "--environments-wanted", "2147483648"])
    assert result.exit_code != 0
    assert "2147483647" in result.output
    assert len(calls) == 1


def test_set_sends_repeated_default_model_flags_as_an_ordered_list() -> None:
    """`--default-model` is repeatable and ORDERED — the CLI must preserve the
    operator's flag order verbatim."""
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            202,
            {
                "chunk_id": "ch_1",
                "graph_id": "gr_1",
                "default_model": ["blizzard:advanced", "blizzard:basic"],
                "default_effort": "high",
                "intended_migration": None,
            },
        )

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(
        hub_group,
        [
            "chunk",
            "set",
            "ch_1",
            "--default-model",
            "blizzard:advanced",
            "--default-model",
            "blizzard:basic",
            "--default-effort",
            "high",
        ],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "http://hub.local:8421/api/chunks/ch_1",
            {"default_model": ["blizzard:advanced", "blizzard:basic"], "default_effort": "high"},
        )
    ]
    assert "default model → blizzard:advanced, blizzard:basic" in result.output
    assert "default effort → high" in result.output


def test_set_omits_a_field_the_operator_did_not_name() -> None:
    """An unnamed field must not reach the body at all."""
    calls: list[object] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append(json)
        return _FakeResponse(
            202,
            {
                "chunk_id": "ch_1",
                "graph_id": "gr_1",
                "default_model": [],
                "default_effort": "high",
                "intended_migration": None,
            },
        )

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "set", "ch_1", "--default-effort", "high"])

    assert result.exit_code == 0, result.output
    assert calls == [{"default_effort": "high"}]


def test_set_with_no_option_at_all_is_a_usage_error() -> None:
    result = CliRunner().invoke(hub_group, ["chunk", "set", "ch_1"])

    assert result.exit_code != 0
    assert "--default-model" in result.output


def test_set_sends_repeated_default_harnesses_flags_as_an_ordered_list() -> None:
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            202,
            {
                "chunk_id": "ch_1",
                "graph_id": "gr_1",
                "default_model": [],
                "default_effort": None,
                "default_harnesses": ["claude_code", "codex"],
                "intended_migration": None,
            },
        )

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(
        hub_group,
        ["chunk", "set", "ch_1", "--default-harnesses", "claude_code", "--default-harnesses", "codex"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("http://hub.local:8421/api/chunks/ch_1", {"default_harnesses": ["claude_code", "codex"]}),
    ]
    assert "default harnesses → claude_code, codex" in result.output


def test_show_reads_both_defaults_back_in_text_mode() -> None:
    """`chunk set` can write both, so text mode has to read both back — otherwise an
    operator can only see what they wrote via `--json`."""

    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunk_id": "ch_1",
                "status": "not_ready",
                "graph_id": "gr_1",
                "current_node_id": "nd_build",
                "latest_epoch": 1,
                "current_node_name": "build",
                "default_model": ["blizzard:advanced", "blizzard:basic"],
                "default_effort": "high",
                "environments_wanted": 3,
                "cost": _cost(),
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "default model: blizzard:advanced, blizzard:basic" in result.output
    assert "environments wanted: 3" in result.output
    assert "default effort: high" in result.output


def test_show_dashes_a_chunk_expressing_no_preference() -> None:
    """No preference set reads as a dash rather than as unknown or as a fabricated
    model name."""

    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunk_id": "ch_1",
                "status": "not_ready",
                "graph_id": "gr_1",
                "current_node_id": "nd_build",
                "latest_epoch": 1,
                "current_node_name": "build",
                "default_model": [],
                "default_effort": None,
                "cost": _cost(),
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "default model: -   default effort: -" in result.output


def test_show_reads_default_harnesses_back_in_text_mode() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunk_id": "ch_1",
                "status": "not_ready",
                "graph_id": "gr_1",
                "current_node_id": "nd_build",
                "latest_epoch": 1,
                "current_node_name": "build",
                "default_model": [],
                "default_effort": None,
                "default_harnesses": ["claude_code", "codex"],
                "cost": _cost(),
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "default harnesses: claude_code, codex" in result.output


# `chunk get` — blocked marking and neighborhood.
# --------------------------------------------------------------------------- #


class _DetailFields(TypedDict, total=False):
    status: str
    blocked: dict[str, str] | None
    neighborhood: dict[str, list[dict[str, str | bool]]]
    route: dict[str, object]
    cost: dict[str, object]
    urgency: dict[str, str]
    history: list[dict[str, object]]


def _detail(chunk_id: str, **extra: Unpack[_DetailFields]) -> _FakeResponse:
    return _FakeResponse(
        200,
        {
            "chunk_id": chunk_id,
            "status": "not_ready",
            "graph_id": "gr_1",
            "current_node_id": "nd_build",
            "latest_epoch": 1,
            "current_node_name": "build",
            "default_model": [],
            "default_effort": None,
            "cost": _cost(),
            **extra,
        },
    )


def test_show_renders_blocked_naming_the_prerequisite() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1", blocked={"prerequisite_chunk_id": "ch_prereq"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "blocked: waiting on ch_prereq" in result.output


def test_show_renders_neighborhood_marking_satisfied_and_unsatisfied() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail(
            "ch_1",
            neighborhood={
                "prerequisites": [
                    {"chunk_id": "ch_a", "status": "done", "satisfied": True},
                    {"chunk_id": "ch_b", "status": "running", "satisfied": False},
                ],
                "dependents": [{"chunk_id": "ch_c", "status": "not_ready", "satisfied": False}],
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "prerequisites: ch_a (satisfied), ch_b (unsatisfied)" in result.output
    assert "dependents: ch_c (unsatisfied)" in result.output


def test_show_gains_no_lines_when_no_blocked_marking_or_edges() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1", blocked=None, neighborhood={"prerequisites": [], "dependents": []})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "blocked" not in result.output
    assert "prerequisites" not in result.output
    assert "dependents" not in result.output
    assert "history:" not in result.output


def test_show_renders_transition_history_with_optional_reasons() -> None:
    history: list[dict[str, object]] = [
        {
            "from_node_id": "nd_review",
            "from_node_name": "review",
            "to_node_id": "nd_build",
            "to_node_name": "build",
            "choice_name": "fail",
            "epoch": 1,
            "recorded_at": "2026-07-21T12:00:00+00:00",
            "reason": "Tests failed",
        },
        {
            "from_node_id": "nd_build",
            "to_node_id": "nd_review",
            "choice_name": None,
            "epoch": 2,
            "recorded_at": "2026-07-21T13:00:00+00:00",
        },
    ]
    bound = bind_stubs(get=lambda *a, **k: _detail("ch_1", history=history))
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "  history:\n    review -> build — Tests failed\n    nd_build -> nd_review\n" in result.output


@pytest.mark.parametrize(("status", "shown"), [("running", True), ("done", False), ("stopped", False)])
def test_show_prints_the_runner_only_while_the_chunk_holds_its_claim(status: str, shown: bool) -> None:
    route: dict[str, object] = {"runner_id": "rn_1", "workspace_id": "ws_1", "environment_ids": ["env_1"]}
    bound = bind_stubs(get=lambda *a, **k: _detail("ch_1", status=status, route=route))
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert ("runner: rn_1  environments: 1" in result.output) is shown


def test_show_folds_an_estimate_into_the_cost_line_with_a_tilde() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1", cost=_cost(estimated_cost_usd=0.03))

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "cost: ~$0.03" in result.output


def test_show_marks_no_estimate_when_none_was_reported() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1", cost=_cost(0.10))

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "cost: $0.10" in result.output
    assert "~$" not in result.output


# `chunk depend` / `chunk release-dependency` — pure clients of the two
# existing dependency routes.
# --------------------------------------------------------------------------- #


def test_depend_declares_the_dependency() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            202,
            {
                "dependency_id": "dep_1",
                "dependent_chunk_id": "ch_1",
                "prerequisite_chunk_id": "ch_2",
                "declared_at": "2026-01-01T00:00:00+00:00",
                "declared_by": "operator",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group, ["chunk", "depend", "ch_1", "ch_2"], env={"BZ_HUB_URL": "http://hub.local:8421"}
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "http://hub.local:8421/api/chunks/ch_1/dependencies",
            {"prerequisite_chunk_id": "ch_2"},
        )
    ]
    assert "ch_1" in result.output
    assert "ch_2" in result.output


def test_depend_refuses_a_dependent_not_editable() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            409, {"type": DEPENDENT_NOT_EDITABLE, "chunk_id": "ch_1", "status": "running", "detail": "not editable"}
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "depend", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "ch_1" in result.output
    assert "running" in result.output


def test_depend_refuses_a_cycle_naming_the_pair() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            409,
            {
                "type": DEPENDENCY_WOULD_CLOSE_CYCLE,
                "dependent_chunk_id": "ch_1",
                "prerequisite_chunk_id": "ch_2",
                "detail": "would close a cycle",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "depend", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "ch_1" in result.output
    assert "ch_2" in result.output
    assert "cycle" in result.output


def test_depend_refuses_an_ephemeral_prerequisite() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"type": PREREQUISITE_EPHEMERAL, "chunk_id": "ch_2", "detail": "ephemeral"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "depend", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "ch_2" in result.output
    assert "ephemeral" in result.output


def test_depend_shows_the_hubs_404_naming_both_chunks() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(404, {"detail": "unknown chunk ch_1 or ch_2"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "depend", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "ch_1" in result.output
    assert "ch_2" in result.output


def test_release_dependency_releases_the_edge() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            202,
            {
                "dependency_id": "dep_1",
                "dependent_chunk_id": "ch_1",
                "prerequisite_chunk_id": "ch_2",
                "declared_at": "2026-01-01T00:00:00+00:00",
                "declared_by": "operator",
                "released_at": "2026-01-02T00:00:00+00:00",
                "released_by": "operator",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["chunk", "release-dependency", "ch_1", "ch_2"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "http://hub.local:8421/api/chunks/ch_1/dependencies/release",
            {"prerequisite_chunk_id": "ch_2"},
        )
    ]
    assert "ch_1" in result.output
    assert "ch_2" in result.output


def test_release_dependency_refuses_when_no_edge_stands() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(
            409,
            {
                "type": NO_STANDING_DEPENDENCY,
                "dependent_chunk_id": "ch_1",
                "prerequisite_chunk_id": "ch_2",
                "detail": "no standing dependency to release",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "release-dependency", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "ch_1" in result.output
    assert "ch_2" in result.output


def test_release_dependency_shows_the_hubs_404() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(404, {"detail": "no dependency of ch_1 on ch_2"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["chunk", "release-dependency", "ch_1", "ch_2"])

    assert result.exit_code != 0
    assert "no dependency of ch_1 on ch_2" in result.output


def test_chunk_list_marks_a_blocked_chunk() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunks": [
                    {
                        "chunk_id": "ch_1",
                        "status": "not_ready",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(),
                        "blocked": {"prerequisite_chunk_id": "ch_prereq"},
                    },
                    {
                        "chunk_id": "ch_2",
                        "status": "ready",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(),
                    },
                ],
                "next_cursor": None,
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "list"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "[blocked on ch_prereq]" in lines[0]
    assert "[blocked" not in lines[1]


def test_chunk_list_folds_an_estimate_into_the_one_cost_figure() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunks": [
                    {
                        "chunk_id": "ch_1",
                        "status": "running",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(estimated_cost_usd=0.12),
                        "blocked": {"prerequisite_chunk_id": "ch_prereq"},
                    },
                    {
                        "chunk_id": "ch_2",
                        "status": "ready",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(0.5),
                    },
                ],
                "next_cursor": None,
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "list"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].endswith("~$0.12  [blocked on ch_prereq]")
    assert lines[1].endswith("$0.50")


def test_chunk_list_drains_every_page() -> None:
    page_1: dict[str, object] = {
        "chunks": [
            {"chunk_id": "ch_1", "status": "ready", "graph_id": "gr_1", "current_node_id": "nd_1", "cost": _cost()},
            {"chunk_id": "ch_2", "status": "ready", "graph_id": "gr_1", "current_node_id": "nd_1", "cost": _cost()},
        ],
        "next_cursor": "cursor-1",
    }
    page_2: dict[str, object] = {
        "chunks": [
            {"chunk_id": "ch_3", "status": "ready", "graph_id": "gr_1", "current_node_id": "nd_1", "cost": _cost()},
        ],
        "next_cursor": None,
    }

    def fake_get(url: str, *, timeout: float, params: dict[str, str] | None = None) -> _FakeResponse:
        if params is not None and params.get("cursor") is not None:
            return _FakeResponse(200, page_2)
        return _FakeResponse(200, page_1)

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "list"])

    assert result.exit_code == 0, result.output
    assert "ch_1" in result.output
    assert "ch_2" in result.output
    assert "ch_3" in result.output


@pytest.mark.parametrize("verb", ["promote", "demote"])
def test_placement_verbs_post_the_anchor_when_named(verb: str) -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object = None, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            202, {"chunk_id": "ch_1", "graph_id": "gr_1", "status": "not_ready", "current_node_id": None}
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group, ["chunk", verb, "ch_1", "--after", "ch_2"], env={"BZ_HUB_URL": "http://hub.local:8421"}
    )

    assert result.exit_code == 0, result.output
    assert calls == [(f"http://hub.local:8421/api/chunks/ch_1/{verb}", {"after_chunk_id": "ch_2"})]


# `chunk` urgency — the list column, the get header, and the set echo.
# --------------------------------------------------------------------------- #


def test_chunk_list_renders_each_chunks_urgency_and_dashes_one_naming_none() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "chunks": [
                    {
                        "chunk_id": "ch_1",
                        "status": "ready",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(),
                        "urgency": {"urgency_id": "urg_1", "slug": "urgent"},
                    },
                    {
                        "chunk_id": "ch_2",
                        "status": "ready",
                        "graph_id": "gr_1",
                        "current_node_id": "nd_1",
                        "cost": _cost(),
                    },
                ],
                "next_cursor": None,
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "list"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].split()[2] == "urgent"
    assert lines[1].split()[2] == "-"


def test_show_header_names_the_chunks_urgency() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1", urgency={"urgency_id": "urg_1", "slug": "urgent"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == "ch_1  status=not_ready  urgency=urgent  graph=gr_1"


def test_show_header_dashes_an_urgency_the_hub_names_none() -> None:
    def fake_get(url: str, *, timeout: float) -> _FakeResponse:
        return _detail("ch_1")

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["chunk", "get", "ch_1"])

    assert result.exit_code == 0, result.output
    assert "  urgency=-  " in result.output.splitlines()[0]


def test_set_urgency_sends_it_alone_and_echoes_the_slug_the_hub_resolved() -> None:
    """The echo names the urgency the hub's view carries, not the argument."""
    calls: list[object] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append(json)
        return _FakeResponse(
            202,
            {
                "chunk_id": "ch_1",
                "graph_id": "gr_1",
                "default_model": [],
                "default_effort": None,
                "intended_migration": None,
                "urgency": {"urgency_id": "urg_1", "slug": "urgent"},
            },
        )

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(hub_group, ["chunk", "set", "ch_1", "--urgency", "urg_1"])

    assert result.exit_code == 0, result.output
    assert calls == [{"urgency": "urg_1"}]
    assert "ch_1: urgency → urgent" in result.output


def test_a_bare_chunk_detail_falls_back_to_graph_id_and_dashes() -> None:
    from winter_fleet.hub.cli.chunk import ChunkDetailLines

    body = {"chunk_id": "ch_1", "status": "ready", "graph_id": "gr_1", "current_node_id": None, "latest_epoch": None}

    assert list(ChunkDetailLines(ChunkDetail.model_validate(body)).lines()) == [
        "ch_1  status=ready  urgency=-  graph=gr_1",
        "  node: -",
        "  default model: -   default effort: -",
        "  default harnesses: -",
        "  environments wanted: 1",
        "  cost: $0.00",
    ]


def test_a_full_chunk_detail_renders_every_line_in_order() -> None:
    from winter_fleet.hub.cli.chunk import ChunkDetailLines

    body = {
        "chunk_id": "ch_1",
        "status": "in_progress",
        "graph_id": "gr_1",
        "graph_name": "basic",
        "current_node_id": "nd_build",
        "latest_epoch": 1,
        "urgency": {"urgency_id": "ur_1", "slug": "high"},
        "current_node_name": "build",
        "default_model": ["opus", "sonnet"],
        "default_effort": "high",
        "default_harnesses": ["claude_code", "codex"],
        "work_refs": [
            {"label": "Fix it", "slug": "gh", "source": "github", "ref": "1"},
            {"source": "github", "ref": "2"},
            {"source": "github", "ref": "3"},
        ],
        "route": {"runner_id": "rn_1", "workspace_id": "ws_1", "environment_ids": ["e1", "e2"]},
        "blocked": {"prerequisite_chunk_id": "ch_0"},
        "neighborhood": {
            "prerequisites": [{"chunk_id": "ch_0", "satisfied": True}, {"chunk_id": "ch_9", "satisfied": False}],
            "dependents": [{"chunk_id": "ch_2", "satisfied": False}],
        },
        "cost": _cost(1.5),
    }

    assert list(ChunkDetailLines(ChunkDetail.model_validate(body)).lines()) == [
        "ch_1  status=in_progress  urgency=high  graph=basic",
        "  node: build",
        "  default model: opus, sonnet   default effort: high",
        "  default harnesses: claude_code, codex",
        "  environments wanted: 1",
        "  pointers: Fix it, github#2, github#3",
        "  runner: rn_1  environments: 2",
        "  blocked: waiting on ch_0",
        "  prerequisites: ch_0 (satisfied), ch_9 (unsatisfied)",
        "  dependents: ch_2 (unsatisfied)",
        "  cost: $1.50",
    ]


def test_a_route_on_a_terminal_chunk_is_not_rendered_and_a_route_without_environments_counts_zero() -> None:
    from winter_fleet.hub.cli.chunk import ChunkDetailLines

    route = {"runner_id": "rn_1", "workspace_id": "ws_1"}
    bare = {"chunk_id": "ch_1", "graph_id": "gr_1", "current_node_id": None, "latest_epoch": None, "route": route}
    done = bare | {"status": "done"}
    live = bare | {"status": "ready"}

    assert not any("runner:" in line for line in ChunkDetailLines(ChunkDetail.model_validate(done)).lines())
    assert "  runner: rn_1  environments: 0" in list(ChunkDetailLines(ChunkDetail.model_validate(live)).lines())


def test_a_chunk_detail_names_its_flow_places() -> None:
    from winter_fleet.hub.cli.chunk import ChunkDetailLines

    place = {
        "flow_id": "fl_1",
        "repository_slug": "blizzard",
        "resource": "r",
        "branch": "b",
        "state": "polling",
        "in_line": True,
        "position": 2,
        "next_poll_at": "2026-10-01T00:00:00Z",
    }
    body = {
        "chunk_id": "ch_1",
        "status": "ready",
        "graph_id": "gr_1",
        "current_node_id": None,
        "latest_epoch": None,
        "flow_places": [place],
    }

    assert "  on blizzard@b (fl_1): polling  position 2  next poll 2026-10-01T00:00:00Z" in list(
        ChunkDetailLines(ChunkDetail.model_validate(body)).lines()
    )


def _chunks_page(policy: dict[str, object] | None) -> Callable[..., _FakeResponse]:
    def fake_get(url: str, *, timeout: float, params: dict[str, object] | None = None) -> _FakeResponse:
        assert (params or {}).get("board_window") == "true"
        return _FakeResponse(200, {"chunks": [], "next_cursor": None, "board_done_policy": policy})

    return fake_get


_POLICY: dict[str, object] = {"window_seconds": 172800, "floor": 10, "done_since": "2026-01-01T00:00:00Z"}
_LEFT_OUT = "older finished chunks are left out; pass --all to list every chunk"


def test_list_notes_on_stderr_that_older_finished_chunks_were_left_out() -> None:
    result = bind_stubs(get=_chunks_page(_POLICY)).runner.invoke(hub_group, ["chunk", "list"])

    assert result.exit_code == 0, result.output
    assert _LEFT_OUT in result.stderr
    assert _LEFT_OUT not in result.stdout


@pytest.mark.parametrize(
    ("policy", "args"),
    [(None, ["chunk", "list"]), (_POLICY, ["chunk", "list", "--json"])],
    ids=["hub-applied-no-window", "json"],
)
def test_list_gives_no_notice_without_a_window_or_with_json(policy: dict[str, object] | None, args: list[str]) -> None:
    result = bind_stubs(get=_chunks_page(policy)).runner.invoke(hub_group, args)

    assert result.exit_code == 0, result.output
    assert _LEFT_OUT not in result.output
