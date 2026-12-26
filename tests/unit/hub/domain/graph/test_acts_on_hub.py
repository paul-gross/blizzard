"""A node's ``acts_on_hub`` — where mint refuses it, and which nodes must agree on it because they can share a session."""

from __future__ import annotations

from typing import Any

import pytest

from tests.support.scaffolding import TEST_CATALOGUE
from winter_fleet.hub.domain.graph.model import GraphDoc, GraphParseError
from winter_fleet.hub.domain.graph.validation import Validator, acts_on_hub_warnings


def _agent(*to: str, acts: bool | None = None, session: str | None = None) -> dict[str, Any]:
    """An agent node with one choice per target, omitting ``acts_on_hub`` and ``session`` when unset."""
    node: dict[str, Any] = {
        "prompt": "work",
        "judgement": {
            "prompt": "judge",
            "choices": {f"c{index}": {"description": "go", "to": target} for index, target in enumerate(to)},
        },
    }
    if acts is not None:
        node["acts_on_hub"] = acts
    if session is not None:
        node["session"] = session
    return node


def _gate(*to: str) -> dict[str, Any]:
    choices = {f"c{index}": {"description": "go", "to": target} for index, target in enumerate(to)}
    return {"judgement": {"by": "human", "choices": choices}}


def _shell(passed: str, failed: str) -> dict[str, Any]:
    choices = {"pass": {"description": "green", "to": passed}, "fail": {"description": "red", "to": failed}}
    return {"mode": "shell", "checks": [], "judgement": {"choices": choices}}


def _hub(landed: str, failed: str) -> dict[str, Any]:
    choices = {"landed": {"description": "in", "to": landed}, "failure": {"description": "no", "to": failed}}
    return {
        "executor": "hub",
        "action": "test.answer",
        "with": {"choice": "failure"},
        "judgement": {"choices": choices},
    }


def _doc(nodes: dict[str, dict[str, Any]], *sessions: str) -> GraphDoc:
    raw: dict[str, object] = {
        "name": "t",
        "entry": next(iter(nodes)),
        "nodes": nodes,
        "sessions": {name: {} for name in sessions},
    }
    return GraphDoc.of(raw)


def _errors(nodes: dict[str, dict[str, Any]], *sessions: str) -> list[str]:
    return Validator.of(_doc(nodes, *sessions), TEST_CATALOGUE).errors


def _mixed(acting: str, other: str, how: str) -> str:
    return (
        f"node `{acting}` sets `acts_on_hub` and can share a session with node `{other}`, which does not: "
        f"{how} — give them separate sessions"
    )


@pytest.mark.parametrize(("authored", "read"), [(True, True), (False, False), (None, False)])
def test_the_key_reads_as_authored_and_false_when_absent(authored: bool | None, read: bool) -> None:
    assert _doc({"a": _agent("done", acts=authored)}).nodes[0].acts_on_hub is read


@pytest.mark.parametrize("value", ["true", "no", 1, [], {}])
def test_a_value_that_is_not_true_or_false_is_refused_naming_the_node(value: object) -> None:
    with pytest.raises(GraphParseError, match=r"node 'a': `acts_on_hub` must be true or false"):
        _doc({"a": {**_agent("done"), "acts_on_hub": value}})


def test_a_hub_node_a_shell_node_and_a_gate_are_each_refused_by_name() -> None:
    nodes = {
        "start": _agent("land", "checks", "sign-off"),
        "land": {**_hub("done", "start"), "acts_on_hub": True},
        "checks": {**_shell("done", "start"), "acts_on_hub": True},
        "sign-off": {**_gate("done"), "acts_on_hub": True},
    }
    assert _errors(nodes) == [
        "hub node `land`: `acts_on_hub` is only legal on a runner node in agent mode",
        "shell node `checks`: must not declare `acts_on_hub`",
        "node `sign-off`: `acts_on_hub` is not legal on a human-judged (gate) node",
    ]


def test_a_node_on_its_own_declared_session_mints_after_a_builder() -> None:
    nodes = {"build": _agent("set-up"), "set-up": _agent("done", acts=True, session="fresh:operate")}
    assert _errors(nodes, "operate") == []


def test_every_sharing_node_that_agrees_mints() -> None:
    nodes = {
        "build": _agent("fix", session="fresh:code"),
        "fix": _agent("tidy", session="resume:code"),
        "tidy": _agent("set-up", session="resume:fix"),
        "set-up": _agent("check", acts=True, session="fresh:operate"),
        "check": _agent("report", acts=True, session="resume:operate"),
        "report": _agent("done", acts=True),
    }
    assert _errors(nodes, "code", "operate") == []


def test_a_plain_resume_of_the_node_before_it_is_refused() -> None:
    how = "`set-up` resumes the chunk's latest session, which `build` can leave"
    nodes = {"build": _agent("set-up", session="fresh"), "set-up": _agent("done", acts=True)}
    assert _errors(nodes) == [_mixed("set-up", "build", how)]


def test_a_loop_back_onto_a_builder_that_resumes_is_refused() -> None:
    nodes = {"build": _agent("set-up"), "set-up": _agent("done", "build", acts=True, session="fresh")}
    how = "`build` resumes the chunk's latest session, which `set-up` can leave"
    assert _errors(nodes) == [_mixed("set-up", "build", how)]


@pytest.mark.parametrize("between", [_gate("set-up"), _shell("set-up", "done"), _hub("set-up", "done")])
def test_a_plain_resume_reaches_past_a_node_that_runs_no_agent(between: dict[str, Any]) -> None:
    how = "`set-up` resumes the chunk's latest session, which `build` can leave"
    nodes = {"build": _agent("between"), "between": between, "set-up": _agent("done", acts=True)}
    assert _errors(nodes) == [_mixed("set-up", "build", how)]


def test_a_plain_resume_stops_at_the_nearest_node_that_runs_an_agent() -> None:
    nodes = {
        "build": _agent("set-up"),
        "set-up": _agent("report", acts=True, session="fresh"),
        "report": _agent("done", acts=True),
    }
    assert _errors(nodes) == []


def test_naming_a_node_that_differs_is_refused() -> None:
    nodes = {
        "build": _agent("review", session="fresh"),
        "review": _agent("set-up", session="fresh"),
        "set-up": _agent("done", acts=True, session="resume:build"),
    }
    assert _errors(nodes) == [_mixed("set-up", "build", "`set-up` resumes `build`")]


def test_two_members_of_a_declared_session_that_differ_are_refused() -> None:
    nodes = {
        "build": _agent("set-up", session="fresh:code"),
        "set-up": _agent("done", acts=True, session="resume:code"),
    }
    assert _errors(nodes, "code") == [_mixed("set-up", "build", "both use the declared session `code`")]


def test_a_chain_of_resumes_and_a_declared_session_is_refused_at_the_link_that_differs() -> None:
    nodes = {
        "build": _agent("fix", session="fresh:code"),
        "fix": _agent("tidy", session="resume:code"),
        "tidy": _agent("set-up", session="resume:fix"),
        "set-up": _agent("done", acts=True, session="resume:tidy"),
    }
    assert _errors(nodes, "code") == [_mixed("set-up", "tidy", "`set-up` resumes `tidy`")]


def test_every_pair_that_differs_is_named() -> None:
    nodes = {
        "build": _agent("set-up", session="fresh:code"),
        "set-up": _agent("fix", acts=True, session="resume:code"),
        "fix": _agent("done", session="resume:code"),
    }
    how = "both use the declared session `code`"
    assert _errors(nodes, "code") == [_mixed("set-up", "build", how), _mixed("set-up", "fix", how)]


def test_the_warning_names_the_flag_and_each_node_only_while_the_flag_is_off() -> None:
    nodes = {"a": _agent("b", acts=True, session="fresh"), "b": _agent("c", acts=True), "c": _agent("done")}
    (warning,) = acts_on_hub_warnings(_doc(nodes), agent_access=False)
    assert "`agent-access`" in warning and "`a`, `b`" in warning and "`c`" not in warning
    assert acts_on_hub_warnings(_doc(nodes), agent_access=True) == []
    assert acts_on_hub_warnings(_doc({"c": _agent("done")}), agent_access=False) == []


def test_marking_a_node_is_a_change_to_the_definition() -> None:
    marked, unmarked = _doc({"a": _agent("done", acts=True)}), _doc({"a": _agent("done", acts=False)})
    assert marked.differs_from(unmarked)
    assert not unmarked.differs_from(_doc({"a": _agent("done")}))
