"""Shell graph authoring and the legacy agent boundary."""

from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import TEST_CATALOGUE
from winter_fleet.hub.domain.graph.model import CheckSpec, GraphDoc, GraphParseError, ProducesSpec
from winter_fleet.hub.domain.graph.validation import Validator
from winter_fleet.hub.graphs import GraphFile


def _shell() -> dict[str, Any]:
    return {
        "mode": "shell",
        "checks": [],
        "judgement": {
            "choices": {
                "pass": {"description": "green", "to": "done"},
                "fail": {"description": "red", "to": "escalate"},
            }
        },
    }


def _doc(node: dict[str, Any]) -> GraphDoc:
    return GraphDoc.of({"name": "test", "entry": "verify", "nodes": {"verify": node}})


def _errors(node: dict[str, Any]) -> str:
    try:
        return "; ".join(Validator.of(_doc(node), TEST_CATALOGUE).errors)
    except GraphParseError as exc:
        return str(exc)


def test_shell_check_objects_and_shorthand_share_one_model() -> None:
    checks = ["lint", {"slug": "test"}, {"slug": "e2e", "timeout": 900}]
    node = _doc({**_shell(), "checks": checks, "checks_timeout": 30}).nodes[0]
    assert node.checks == [CheckSpec("lint", 30), CheckSpec("test", 30), CheckSpec("e2e", 900)]


@pytest.mark.parametrize("timeout", [None, False, True, 0, -1, 1.5, "10"])
def test_invalid_check_timeout(timeout: object) -> None:
    assert "timeout" in _errors({**_shell(), "checks": [{"slug": "test", "timeout": timeout}]})


@pytest.mark.parametrize("mode", [None, "command", False, ["shell"]])
def test_mode_is_explicit_and_closed(mode: object) -> None:
    error = _errors({**_shell(), "mode": mode})
    assert "verify" in error and "mode" in error


@pytest.mark.parametrize("mode", ["shell", "agent"])
def test_hub_has_no_runner_mode(mode: str) -> None:
    assert "mode" in _errors({**_shell(), "executor": "hub", "mode": mode})


@pytest.mark.parametrize("checks", [None, "build", ["make test"], ["./build"], ["Bad"], [123], [False], [""]])
def test_names_are_not_coerced_or_interpreted_as_commands(checks: object) -> None:
    error = _errors({**_shell(), "checks": checks})
    assert "verify" in error and "checks" in error


def test_required_list_may_be_empty_and_names_need_no_definition() -> None:
    missing = _shell()
    del missing["checks"]
    assert "checks" in _errors(missing)
    assert not _errors({**_shell(), "checks_timeout": 8})
    assert not _errors({**_shell(), "checks": ["build", "test_web", "0-a"]})


@pytest.mark.parametrize("timeout", [False, True, None, 0, -1, 1.5, "2"])
def test_timeout_is_strictly_positive_integer(timeout: object) -> None:
    assert "checks_timeout" in _errors({**_shell(), "checks_timeout": timeout})


def test_all_forbidden_fields_are_reported_even_when_empty() -> None:
    fields: dict[str, object] = {
        "session": "resume",
        "prompt": None,
        "checks_cwd": "",
        "produces": [],
        "action": None,
        "with": {},
        "run": [],
        "poll_timeout": None,
        "poll_interval": None,
        "time_limit_seconds": 30,
        "nudges": None,
        "acts_on_hub": False,
    }
    node = _shell()
    node.update(fields)
    node["judgement"]["prompt"] = ""
    node["judgement"]["choices"]["pass"]["requires_checks"] = False
    errors = _errors(node)
    for field in [*fields, "judgement.prompt", "requires_checks"]:
        assert field in errors


def test_worker_choices_are_exact_and_targets_are_validated() -> None:
    node = _shell()
    node["judgement"]["by"] = "human"
    choices = node["judgement"]["choices"]
    choices["pass"]["to"] = "missing"
    choices["error"] = choices.pop("fail")
    errors = _errors(node)
    assert "worker" in errors and "fail" in errors and "missing" in errors


def test_shell_prompts_are_refused_before_file_lookup(tmp_path: Path) -> None:
    path = tmp_path / "graph.yaml"
    path.write_text("""
name: test
entry: start
nodes:
  start:
    session: resume:verify
    judgement:
      prompt: Judge this
      choices:
        go: {description: go, to: verify, prompt_addendum: missing.md}
  verify:
    mode: shell
    checks: []
    prompt: missing.md
    judgement:
      prompt: missing.md
      choices:
        pass: {description: green, to: done}
        fail: {description: red, to: start}
""")
    errors = "; ".join(Validator.of(GraphFile(path).doc, TEST_CATALOGUE).errors)
    assert "session" in errors and "prompt_addendum" in errors and "judgement.prompt" in errors


def test_reports_are_node_scoped_but_cannot_shadow_a_graph_asset() -> None:
    first = _shell()
    first["judgement"]["choices"]["pass"]["to"] = "second"
    body: dict[str, object] = {"name": "test", "entry": "first", "nodes": {"first": first, "second": _shell()}}
    doc = GraphDoc.of(body)
    assert not Validator.of(doc, TEST_CATALOGUE).errors
    assert all(node.outputs() == [ProducesSpec("check-report")] and not node.produces for node in doc.nodes)
    collision = GraphDoc.of({**body, "artifacts": {"check-report": "unused graph text"}})
    assert any("check-report" in error for error in Validator.of(collision, TEST_CATALOGUE).errors)


def test_only_shell_changes_runner_identity() -> None:
    node = _shell()
    del node["mode"]
    legacy = _doc(node)
    assert not legacy.differs_from(_doc({**node, "mode": "agent"}))
    assert legacy.differs_from(_doc(_shell()))


@pytest.mark.parametrize("key", ["stuck_after", "park_poll_floor_seconds", "action_timeout_seconds"])
def test_a_shell_node_refuses_a_hub_override_key_naming_it(key: str) -> None:
    assert f"node `verify`: `{key}` is only legal on a hub node" in _errors({**_shell(), key: 5})
