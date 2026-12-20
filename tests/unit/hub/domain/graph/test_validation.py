"""Graph mint-time validation (unit tier) — the graph validation rules.

Errors reject; warnings mint flagged. Pins the entry node exists, each ``to``
resolves, judgement kind matches executor, the retry escape hatch is well-formed, and
reachability warns without rejecting."""

from __future__ import annotations

from typing import Any

import pytest

from tests.support.scaffolding import TEST_CATALOGUE
from winter_fleet.hub.domain.graph.model import GraphDoc, GraphParseError, NodeDoc, SessionDecl
from winter_fleet.hub.domain.graph.validation import Validator


@pytest.mark.parametrize("value, expected", [("3", 3), (2.5, 2), (b"4", 4), (True, 1)])
def test_retry_max_preserves_int_coercion(value: object, expected: int) -> None:
    assert NodeDoc.of("build", {"retries": {"max": value}}).retries_max == expected


@pytest.mark.parametrize("value", ["abc", [], float("inf")])
def test_retry_max_refuses_non_numeric_values(value: object) -> None:
    with pytest.raises(GraphParseError, match=r"node 'build': `retries\.max` must be a whole number"):
        NodeDoc.of("build", {"retries": {"max": value}})


def test_action_arguments_record_malformed_lists() -> None:
    node = NodeDoc.of("build", {"with": {"good": ["a", "b"], "bad": ["a", 1], 2: "value"}})
    assert node.action_args == {"good": ("a", "b"), "2": ("value",)}
    assert node.malformed_action_args == ("bad",)


def test_session_refuses_non_string_unknown_keys_as_a_parse_error() -> None:
    with pytest.raises(GraphParseError):
        SessionDecl.of("code", {1: "value"})


def _min_build_deliver() -> dict[str, Any]:
    return {
        "name": "t",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "built-in prose",
                "judgement": {
                    "prompt": "judge prose",
                    "choices": {
                        "pass": {"description": "ok", "to": "deliver"},
                        "fail": {"description": "no", "to": "build"},
                    },
                },
                "retries": {"max": 2, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "test.answer",
                "with": {"choice": "failure"},
                "judgement": {
                    "choices": {
                        "landed": {"description": "landed", "to": "done"},
                        "conflict": {"description": "conflict", "to": "build"},
                        "failure": {"description": "a command failed", "to": "build"},
                    }
                },
            },
        },
    }


def test_valid_build_deliver_graph_passes_with_no_errors_or_warnings() -> None:
    result = Validator.of(GraphDoc.of(_min_build_deliver()), TEST_CATALOGUE).result
    assert result.ok
    assert result.errors == []
    # The `deliver` node's authored `landed -> done` choice makes a path to the
    # terminal exist, so no "no path to done" warning fires.
    assert result.warnings == []


def test_entry_naming_a_missing_node_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["entry"] = "nope"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("entry" in e for e in result.errors)


def test_choice_to_that_resolves_nowhere_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["to"] = "ghost"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("resolves to no node" in e for e in result.errors)


def test_choice_to_done_terminal_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["to"] = "done"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_worker_node_without_judgement_prompt_is_an_error() -> None:
    doc = _min_build_deliver()
    del doc["nodes"]["build"]["judgement"]["prompt"]
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("judgement.prompt" in e for e in result.errors)


def test_human_gate_with_a_judgement_prompt_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["gate"] = {
        "executor": "runner",
        "judgement": {
            "by": "human",
            "prompt": "should not be here",
            "choices": {"approve": {"description": "ship", "to": "deliver"}},
        },
    }
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["to"] = "gate"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("must not declare `judgement.prompt`" in e for e in result.errors)


def test_hub_node_choice_with_an_arbitrary_name_is_legal() -> None:
    """#67: no node name is privileged, and a hub node's choices are checked
    generically like a worker node's — any choice name is legal, not just a
    machinery-known outcome."""
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"] = {
        "choices": {
            "bogus": {"description": "x", "to": "build"},
            "failure": {"description": "failed", "to": "build"},
        }
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_hub_node_overriding_conflict_routing_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"] = {
        "choices": {
            "conflict": {"description": "merge conflicted", "to": "build"},
            "failure": {"description": "failed", "to": "build"},
        }
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_hub_node_choice_routing_straight_to_the_terminal_is_legal() -> None:
    """#67: no choice is restricted from routing straight to `done` — the still-special
    deliver node's "only `landed` finalizes" rule is retired along with the rest of the
    special case; a hub node's routing is checked exactly like a worker node's."""
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"] = {
        "choices": {
            "conflict": {"description": "merge conflicted", "to": "done"},
            "failure": {"description": "failed", "to": "build"},
        }
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_hub_node_without_a_failure_choice_is_an_error() -> None:
    doc = _min_build_deliver()
    del doc["nodes"]["deliver"]["judgement"]["choices"]["failure"]
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`deliver`" in e and "`failure`" in e for e in result.errors)


def test_hub_node_with_a_failure_choice_and_no_success_choice_mints() -> None:
    doc = _min_build_deliver()
    assert "success" not in doc["nodes"]["deliver"]["judgement"]["choices"]
    assert Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.ok


def test_bad_retries_exhausted_target_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["retries"]["exhausted"] = "retry-forever"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("retries.exhausted" in e for e in result.errors)


def test_bare_resume_session_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["session"] = "resume"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_fresh_session_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["session"] = "fresh"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_targeted_resume_naming_an_existing_node_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["session"] = "resume:deliver"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok


def test_targeted_resume_naming_an_absent_node_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["session"] = "resume:ghost"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    # `resume:<name>` resolves declared-session-first, node-second (#144), so the
    # dangling-reference message names both tiers.
    assert any("resume:ghost" in e and "names neither a declared session nor a node" in e for e in result.errors), (
        result.errors
    )


@pytest.mark.parametrize("bad", ["resume:", "fresh:", "bogus"])
def test_malformed_session_forms_are_validation_errors(bad: str) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["session"] = bad
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("malformed session" in e for e in result.errors), result.errors


def test_unreachable_node_is_a_warning_not_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["orphan"] = {
        "executor": "runner",
        "prompt": "p",
        "judgement": {"prompt": "j", "choices": {"pass": {"description": "ok", "to": "done"}}},
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok  # warnings do not reject
    assert any("unreachable" in w for w in result.warnings)


def test_entry_reaching_no_terminal_is_a_warning_not_an_error() -> None:
    """``edges.md``: an entry with no path to the terminal is a mint-time warning, and the
    definition still mints — the reachability warning's second arm, distinct from an
    unreachable node."""
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"]["choices"]["landed"]["to"] = "build"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok  # warnings do not reject
    assert not any("unreachable" in w for w in result.warnings)  # both nodes are reached
    assert any("no path from entry" in w and "terminal" in w for w in result.warnings)


# --- The reserved escalation target -------------------------------------------


def test_choice_to_escalate_on_a_runner_node_mints_with_no_errors_or_warnings() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["judgement"]["choices"]["unfulfillable"] = {
        "description": "no worker can complete a step",
        "to": "escalate",
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok
    assert result.warnings == []


def test_choice_to_escalate_on_a_hub_node_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"]["choices"]["failure"]["to"] = "escalate"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("`to: escalate` is only legal on a runner node" in e for e in result.errors)


def test_a_node_named_escalate_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["escalate"] = doc["nodes"].pop("deliver")
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["to"] = "escalate"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("name is reserved" in e for e in result.errors)


def test_an_escalate_edge_does_not_satisfy_the_path_to_the_terminal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"] = {
        "executor": "runner",
        "prompt": "p",
        "judgement": {"prompt": "j", "choices": {"stuck": {"description": "x", "to": "escalate"}}},
    }
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok
    assert any("no path from entry" in w for w in result.warnings)


# --- Checks gating ------------------------------------------------


def test_requires_checks_on_a_node_with_checks_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["checks"] = ["mise run lint"]
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["requires_checks"] = True
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_checks_cwd_and_timeout_on_a_node_with_checks_are_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["checks"] = ["mise run lint"]
    doc["nodes"]["build"]["checks_cwd"] = "blizzard"
    doc["nodes"]["build"]["checks_timeout"] = 300
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_requires_checks_on_a_node_with_no_checks_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["requires_checks"] = True
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any(
        "requires_checks` is only legal on a choice whose node declares `checks:`" in e for e in result.errors
    ), result.errors


def test_requires_checks_on_a_human_gate_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["gate"] = {
        "executor": "runner",
        "checks": ["mise run lint"],
        "judgement": {
            "by": "human",
            "choices": {"approve": {"description": "ship", "to": "deliver", "requires_checks": True}},
        },
    }
    doc["nodes"]["build"]["judgement"]["choices"]["pass"]["to"] = "gate"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("not legal on a human-judged (gate) node" in e for e in result.errors), result.errors


def test_requires_checks_on_a_hub_node_choice_is_an_error() -> None:
    # A hub node can never declare `checks:` (rejected on its own), so a `requires_checks`
    # choice there is doubly illegal — at minimum the no-`checks:` rule fires.
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["judgement"]["choices"]["landed"]["requires_checks"] = True
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any(
        "requires_checks` is only legal on a choice whose node declares `checks:`" in e for e in result.errors
    ), result.errors


def test_checks_cwd_on_a_node_with_no_checks_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["checks_cwd"] = "blizzard"
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`checks_cwd` is only legal on a node that declares `checks:`" in e for e in result.errors), (
        result.errors
    )


def test_checks_timeout_on_a_node_with_no_checks_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["checks_timeout"] = 300
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`checks_timeout` is only legal on a node that declares `checks:`" in e for e in result.errors), (
        result.errors
    )


def test_non_positive_checks_timeout_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["checks"] = ["mise run lint"]
    doc["nodes"]["build"]["checks_timeout"] = 0
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`checks_timeout` must be a positive number of seconds" in e for e in result.errors), result.errors


def test_a_positive_time_limit_on_a_runner_node_is_legal() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["time_limit_seconds"] = 1800
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_a_time_limit_on_a_hub_node_is_an_error() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["time_limit_seconds"] = 1800
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("hub node `deliver`: `time_limit_seconds` is only legal on runner nodes" in e for e in result.errors), (
        result.errors
    )


@pytest.mark.parametrize("limit", [0, -5, 2_147_483_648, 10**30])
def test_a_time_limit_outside_the_storable_range_is_an_error(limit: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["time_limit_seconds"] = limit
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert any("`time_limit_seconds` must be a positive number of seconds" in e for e in result.errors), result.errors


@pytest.mark.parametrize("limit", [30.5, True, "abc"])
def test_a_time_limit_that_is_not_a_whole_number_fails_to_parse(limit: object) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["time_limit_seconds"] = limit
    with pytest.raises(GraphParseError, match="`time_limit_seconds` must be a whole number"):
        GraphDoc.of(doc)


# --- Retired node keys ------------------------------------------------------


@pytest.mark.parametrize("value", [True, False])
def test_a_node_declaring_the_retired_proposes_work_items_key_is_refused_naming_it(value: bool) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["proposes_work_items"] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert not result.ok
    assert any("node `build`: retired key `proposes_work_items`" in e for e in result.errors), result.errors


def test_the_same_graph_without_the_retired_key_mints() -> None:
    result = Validator.of(GraphDoc.of(_min_build_deliver()), TEST_CATALOGUE).result
    assert result.ok, result.errors
    assert result.warnings == []


def _build_pass(doc: dict[str, Any]) -> dict[str, Any]:
    return doc["nodes"]["build"]["judgement"]["choices"]["pass"]


@pytest.mark.parametrize("model", [["a", "b"], True])
def test_a_choice_model_that_is_not_a_single_value_is_refused_naming_the_node_and_choice(model: object) -> None:
    doc = _min_build_deliver()
    _build_pass(doc).update(to="graph:other", model=model)
    with pytest.raises(GraphParseError, match="node 'build' choice 'pass': `model` must be a single value"):
        GraphDoc.of(doc)


@pytest.mark.parametrize("model", ["", "  "])
def test_an_empty_migration_choice_model_is_an_error(model: str) -> None:
    doc = _min_build_deliver()
    _build_pass(doc).update(to="graph:other", model=model)
    errors = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.errors
    assert errors == ["node `build` choice `pass`: `model` must be a non-empty string"]


@pytest.mark.parametrize("cwd", ["/abs", "..", "../..", "a/../../b"])
def test_a_checks_cwd_outside_the_workdir_is_an_error(cwd: str) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"].update(checks=["true"], checks_cwd=cwd)
    errors = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.errors
    assert len(errors) == 1 and "`checks_cwd` must be a relative path inside the checks base" in errors[0]


@pytest.mark.parametrize("cwd", ["repo", "a/../b", "..foo", "."])
def test_a_checks_cwd_inside_the_workdir_is_accepted(cwd: str) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"].update(checks=["true"], checks_cwd=cwd)
    assert Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.errors == []


@pytest.mark.parametrize("to", ["graph:other", "escalate"])
def test_a_prompt_addendum_on_a_target_nothing_arrives_along_is_an_error(to: str) -> None:
    doc = _min_build_deliver()
    _build_pass(doc).update(to=to, prompt_addendum="mind the gap")
    errors = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.errors
    assert len(errors) == 1 and f"`prompt_addendum` is not legal on `to: {to}`" in errors[0]


def test_a_prompt_addendum_on_a_same_graph_edge_is_accepted() -> None:
    doc = _min_build_deliver()
    _build_pass(doc)["prompt_addendum"] = "mind the gap"
    assert Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result.errors == []


# --- A hub node's overrides of hub settings ---------------------------------

_HUB_OVERRIDE_KEYS = ["stuck_after", "park_poll_floor_seconds", "action_timeout_seconds"]


@pytest.mark.parametrize("key", _HUB_OVERRIDE_KEYS)
@pytest.mark.parametrize("value", [1, 2_147_483_647])
def test_a_hub_override_key_in_range_on_a_hub_node_mints(key: str, value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"][key] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


@pytest.mark.parametrize("key", _HUB_OVERRIDE_KEYS)
@pytest.mark.parametrize("value", [0, -1, 2_147_483_648])
def test_a_hub_override_key_out_of_range_is_refused_naming_the_node_and_key(key: str, value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"][key] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == [f"hub node `deliver`: `{key}` must be from 1 to 2147483647"]


@pytest.mark.parametrize("key", _HUB_OVERRIDE_KEYS)
def test_a_hub_override_key_on_an_agent_node_is_refused_naming_the_node_and_key(key: str) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"][key] = 5
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == [f"node `build`: `{key}` is only legal on a hub node (`executor: hub`)"]


@pytest.mark.parametrize("key", _HUB_OVERRIDE_KEYS)
@pytest.mark.parametrize("value", ["90s", 1.5, True])
def test_a_hub_override_key_that_is_no_whole_number_is_a_parse_error_naming_the_node_and_key(
    key: str, value: object
) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"][key] = value
    with pytest.raises(GraphParseError, match=f"node 'deliver': `{key}` must be a whole number"):
        GraphDoc.of(doc)


# --- A hub node's inherited-failure rerun count ------------------------------


@pytest.mark.parametrize("value", [0, 1, 2_147_483_647])
def test_ci_reruns_in_range_on_a_hub_node_mints(value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["ci_reruns"] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


@pytest.mark.parametrize("value", [-1, 2_147_483_648])
def test_ci_reruns_out_of_range_is_refused_naming_the_node(value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["ci_reruns"] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == ["hub node `deliver`: `ci_reruns` must be from 0 to 2147483647"]


def test_ci_reruns_on_a_runner_node_is_refused_naming_the_node() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["ci_reruns"] = 2
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == ["node `build`: `ci_reruns` is only legal on a hub node (`executor: hub`)"]


# --- A runner node's per-attempt nudge count ---------------------------------


@pytest.mark.parametrize("value", [0, 2, 2_147_483_647])
def test_nudges_in_range_on_an_agent_node_mints(value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["nudges"] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.ok, result.errors


@pytest.mark.parametrize("value", [-1, 2_147_483_648])
def test_nudges_out_of_range_is_refused_naming_the_node(value: int) -> None:
    doc = _min_build_deliver()
    doc["nodes"]["build"]["nudges"] = value
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == ["node `build`: `nudges` must be from 0 to 2147483647"]


def test_nudges_on_a_hub_node_is_refused_naming_the_node() -> None:
    doc = _min_build_deliver()
    doc["nodes"]["deliver"]["nudges"] = 1
    result = Validator.of(GraphDoc.of(doc), TEST_CATALOGUE).result
    assert result.errors == ["hub node `deliver`: `nudges` is only legal on runner nodes"]
