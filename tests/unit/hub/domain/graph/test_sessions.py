"""The graph-level ``sessions:`` map — parse, validate, reify, round-trip.

A graph gains named session declarations (``model`` preference list, ``effort``,
``rotate:`` thresholds); nodes reference one by name. The equality tests are
load-bearing: mint compares re-parsed docs, so a ``sessions:`` edit
``GraphDoc.of`` misses would leave reconciliation unable to see it."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine

from tests.support.scaffolding import TEST_CATALOGUE, scoped_connections
from winter_fleet import __version__
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import SessionMode
from winter_fleet.hub.domain.graph.authoring import Reification
from winter_fleet.hub.domain.graph.model import SESSION_KNOWN_KEYS, GraphDoc, GraphParseError, RotatePolicy, SessionDecl
from winter_fleet.hub.domain.graph.validation import Validator
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.schema import metadata, tenants
from winter_fleet.hub.tenancy import TenantId


def _doc(*, sessions: dict[str, Any] | None = None, build_session: str = "resume") -> dict[str, Any]:
    """A two-node graph with an authorable ``sessions:`` block and a settable
    ``build`` node ``session:`` — the one axis every test below varies."""
    raw: dict[str, Any] = {
        "name": "t",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "build prose",
                "session": build_session,
                "judgement": {
                    "prompt": "judge prose",
                    "choices": {"pass": {"description": "ok", "to": "done"}},
                },
            },
            "review": {
                "executor": "runner",
                "prompt": "review prose",
                "judgement": {
                    "prompt": "judge prose",
                    "choices": {"pass": {"description": "ok", "to": "done"}},
                },
            },
        },
    }
    if sessions is not None:
        raw["sessions"] = sessions
    return raw


# GraphDoc.of — the top-level `sessions:` map.
# --------------------------------------------------------------------------- #


def test_a_graph_with_no_sessions_block_parses_to_an_empty_map() -> None:
    # Every graph minted before #144 — the shape the whole change must leave alone.
    assert GraphDoc.of(_doc()).sessions == {}


def test_a_full_session_declaration_parses_every_field() -> None:
    doc = GraphDoc.of(
        _doc(
            sessions={
                "code": {
                    "model": ["blizzard:basic", "gpt-5.3-codex"],
                    "effort": "medium",
                    "rotate": {
                        "max_context_tokens": 120000,
                        "max_transcript_bytes": 20000000,
                        "max_invocations": 30,
                    },
                }
            }
        )
    )
    assert doc.sessions == {
        "code": SessionDecl(
            name="code",
            model=["blizzard:basic", "gpt-5.3-codex"],
            effort="medium",
            rotate=RotatePolicy(
                max_context_tokens=120000,
                max_transcript_bytes=20000000,
                max_invocations=30,
            ),
        )
    }


def test_a_bare_declaration_parses_to_no_model_no_effort_no_rotation() -> None:
    doc = GraphDoc.of(_doc(sessions={"gate": {}}))
    assert doc.sessions == {"gate": SessionDecl(name="gate")}


def test_a_single_string_model_normalizes_to_a_one_entry_list() -> None:
    doc = GraphDoc.of(_doc(sessions={"gate": {"model": "blizzard:basic"}}))
    assert doc.sessions["gate"].model == ["blizzard:basic"]


def test_a_partial_rotate_block_leaves_the_undeclared_thresholds_unset() -> None:
    doc = GraphDoc.of(_doc(sessions={"code": {"rotate": {"max_invocations": 30}}}))
    assert doc.sessions["code"].rotate == RotatePolicy(max_invocations=30)


def test_a_declaration_with_no_rotate_block_carries_no_policy_at_all() -> None:
    # `None`, not an all-null RotatePolicy: the two must stay distinguishable so a
    # round-tripped graph compares equal to the reified one (see the store test below).
    assert GraphDoc.of(_doc(sessions={"gate": {}})).sessions["gate"].rotate is None


def test_declaration_order_is_the_authored_order() -> None:
    doc = GraphDoc.of(_doc(sessions={"planning": {}, "code": {}, "gate": {}}))
    assert list(doc.sessions) == ["planning", "code", "gate"]


def test_every_known_session_key_is_accepted() -> None:
    doc = GraphDoc.of(
        _doc(
            sessions={
                "code": {
                    "model": ["blizzard:basic"],
                    "effort": "medium",
                    "rotate": {"max_invocations": 30},
                    "compaction_window": "150000",
                    "harnesses": ["claude_code"],
                }
            }
        )
    )
    assert doc.sessions["code"].compaction_window == "150000"
    assert doc.sessions["code"].harnesses == ["claude_code"]


# harnesses — the acceptable harness set, `model`'s own parse shape.
# --------------------------------------------------------------------------- #


def test_harnesses_parses_in_authored_order() -> None:
    doc = GraphDoc.of(_doc(sessions={"code": {"harnesses": ["claude_code", "codex"]}}))
    assert doc.sessions["code"].harnesses == ["claude_code", "codex"]


def test_a_single_string_harnesses_normalizes_to_a_one_entry_list() -> None:
    doc = GraphDoc.of(_doc(sessions={"gate": {"harnesses": "claude_code"}}))
    assert doc.sessions["gate"].harnesses == ["claude_code"]


def test_a_bare_declaration_carries_no_harnesses_constraint() -> None:
    assert GraphDoc.of(_doc(sessions={"gate": {}})).sessions["gate"].harnesses == []


def test_an_unknown_session_key_is_rejected_naming_the_key() -> None:
    with pytest.raises(GraphParseError) as exc_info:
        GraphDoc.of(_doc(sessions={"code": {"compaction_window": "150000", "not_a_real_key": "x"}}))
    message = str(exc_info.value)
    assert "not_a_real_key" in message
    assert "compaction_window" not in message.split("recognizes only")[0]


def test_a_non_string_session_key_is_rejected_as_a_parse_error_naming_it() -> None:
    with pytest.raises(GraphParseError) as exc_info:
        GraphDoc.of(_doc(sessions={"code": {1: "x"}}))
    assert "1" in str(exc_info.value).split("recognizes only")[0]


def test_an_unknown_session_key_error_lists_every_recognised_key() -> None:
    with pytest.raises(GraphParseError) as exc_info:
        GraphDoc.of(_doc(sessions={"code": {"not_a_real_key": "x"}}))
    recognised = str(exc_info.value).split("recognizes only ")[1]
    assert recognised == str(sorted(SESSION_KNOWN_KEYS))


def test_an_unknown_session_key_error_names_the_session_and_the_hub_version() -> None:
    from winter_fleet import __version__

    with pytest.raises(GraphParseError) as exc_info:
        GraphDoc.of(_doc(sessions={"code": {"typo_field": "x"}}))
    message = str(exc_info.value)
    assert "session 'code'" in message
    assert "typo_field" in message
    assert __version__ in message


# GraphDoc equality — what `mint_if_changed` / `graph_sync` compare on.
# --------------------------------------------------------------------------- #


def test_two_docs_differing_only_in_a_session_model_are_not_equal() -> None:
    a = GraphDoc.of(_doc(sessions={"code": {"model": ["blizzard:basic"]}}))
    b = GraphDoc.of(_doc(sessions={"code": {"model": ["blizzard:advanced"]}}))
    assert a != b


def test_two_docs_differing_only_in_a_rotate_threshold_are_not_equal() -> None:
    a = GraphDoc.of(_doc(sessions={"code": {"rotate": {"max_invocations": 30}}}))
    b = GraphDoc.of(_doc(sessions={"code": {"rotate": {"max_invocations": 40}}}))
    assert a != b


def test_adding_a_session_declaration_makes_a_doc_unequal_to_one_without() -> None:
    assert GraphDoc.of(_doc()) != GraphDoc.of(_doc(sessions={"code": {}}))


def test_two_identically_authored_docs_are_equal() -> None:
    body = {"code": {"model": ["blizzard:basic"], "effort": "medium", "rotate": {"max_invocations": 30}}}
    assert GraphDoc.of(_doc(sessions=body)) == GraphDoc.of(_doc(sessions=body))


# Validation — the reference-namespace rules.
# --------------------------------------------------------------------------- #


def test_a_declared_session_that_a_node_references_validates() -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {}}, build_session="fresh:code")), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_a_session_name_colliding_with_a_node_name_is_rejected() -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"review": {}})), TEST_CATALOGUE).result
    assert not result.ok
    assert any("may not collide with a node name" in e for e in result.errors)


def test_fresh_naming_no_declared_session_is_rejected() -> None:
    result = Validator.of(GraphDoc.of(_doc(build_session="fresh:code")), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`fresh:code` names no declared session" in e for e in result.errors)


def test_fresh_naming_a_node_is_rejected_even_though_the_node_exists() -> None:
    # `fresh` always mints, and a session minted at node `review` is not in `build`'s
    # implicit lineage — so `fresh:<node>` would name nothing.
    result = Validator.of(GraphDoc.of(_doc(build_session="fresh:review")), TEST_CATALOGUE).result
    assert not result.ok
    assert any("never a node" in e for e in result.errors)


def test_resume_naming_a_declared_session_validates() -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {}}, build_session="resume:code")), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_resume_naming_a_node_still_validates_with_no_sessions_declared() -> None:
    # #115's `resume:<node>` — the second tier of the two-tier resolution, and the
    # back-compat guarantee for every graph minted before #144.
    result = Validator.of(GraphDoc.of(_doc(build_session="resume:review")), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_resume_naming_neither_a_session_nor_a_node_is_rejected() -> None:
    result = Validator.of(GraphDoc.of(_doc(build_session="resume:nowhere")), TEST_CATALOGUE).result
    assert not result.ok
    assert any("names neither a declared session nor a node" in e for e in result.errors)


@pytest.mark.parametrize("raw", ["resume:", "fresh:", "bogus"])
def test_a_malformed_session_value_names_every_legal_form(raw: str) -> None:
    result = Validator.of(GraphDoc.of(_doc(build_session=raw)), TEST_CATALOGUE).result
    assert not result.ok
    message = next(e for e in result.errors if "malformed session value" in e)
    for form in ("`fresh`", "`resume`", "`resume:<node>`", "`fresh:<session>`", "`resume:<session>`"):
        assert form in message


def test_an_empty_effort_string_is_rejected() -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"effort": "  "}})), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`effort` must be a non-empty string" in e for e in result.errors)


def test_an_unrecognized_effort_value_is_accepted_by_the_hub() -> None:
    # The hub cannot see runner `[effort.aliases]` config, so recognizing the value is the
    # adapter's job (`bzh:one-owner`) — the hub checks only that it is a non-empty string.
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"effort": "glacial"}})), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_an_empty_compaction_window_string_is_rejected() -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"compaction_window": "  "}})), TEST_CATALOGUE).result
    assert not result.ok
    assert any("`compaction_window` must be a non-empty string" in e for e in result.errors)


def test_an_unrecognized_compaction_window_value_is_accepted_by_the_hub() -> None:
    # Same rule as effort: the adapter's vocabulary to recognize, not the
    # hub's — the hub checks only that it is a non-empty string.
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"compaction_window": "bogus"}})), TEST_CATALOGUE).result
    assert result.ok, result.errors


def test_an_unrecognized_model_preference_is_accepted_by_the_hub() -> None:
    # Same reason: a model entry is an opaque preference string hub-side; resolution
    # belongs to the adapter.
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"model": ["not-a-real-model"]}})), TEST_CATALOGUE).result
    assert result.ok, result.errors


@pytest.mark.parametrize("field", ["max_context_tokens", "max_transcript_bytes", "max_invocations"])
def test_a_non_positive_rotate_threshold_is_rejected(field: str) -> None:
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"rotate": {field: 0}}})), TEST_CATALOGUE).result
    assert not result.ok
    assert any(f"`rotate.{field}` must be a positive number" in e for e in result.errors)


def test_a_declared_but_unreferenced_session_is_legal() -> None:
    # An unreferenced *node* warns; an unreferenced declaration does not even do that —
    # it is inert data, and warning on it would fire on every mid-edit graph.
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {}})), TEST_CATALOGUE).result
    assert result.ok, result.errors


# harnesses validation — an authored empty list is rejected at parse; a duplicate or blank
# entry fails validation; fleet availability is never checked, so an unknown harness name still mints.


def test_an_empty_harnesses_list_is_rejected_naming_the_rule() -> None:
    with pytest.raises(GraphParseError) as exc_info:
        GraphDoc.of(_doc(sessions={"code": {"harnesses": []}}))
    assert "harnesses" in str(exc_info.value)
    assert "empty list" in str(exc_info.value)


def test_an_empty_model_list_is_a_valid_no_preference_declaration() -> None:
    doc = GraphDoc.of(_doc(sessions={"x": {"model": []}}))

    result = Validator.of(doc, TEST_CATALOGUE).result
    assert result.ok, result.errors
    minted = Reification.of(doc, FixedClock(datetime(2026, 1, 1, tzinfo=UTC))).graph.session_by_name("x")
    assert minted is not None and minted.model == []


def test_a_duplicate_harnesses_entry_is_rejected_naming_the_rule() -> None:
    result = Validator.of(
        GraphDoc.of(_doc(sessions={"code": {"harnesses": ["claude_code", "claude_code"]}})), TEST_CATALOGUE
    ).result
    assert not result.ok
    assert any("`harnesses` entries must be unique" in e for e in result.errors)


def test_a_duplicate_harnesses_entry_after_trimming_is_rejected() -> None:
    result = Validator.of(
        GraphDoc.of(_doc(sessions={"code": {"harnesses": ["claude_code", " claude_code "]}})), TEST_CATALOGUE
    ).result
    assert not result.ok
    assert any("`harnesses` entries must be unique" in e for e in result.errors)


def test_a_blank_harnesses_entry_is_rejected_naming_the_rule() -> None:
    result = Validator.of(
        GraphDoc.of(_doc(sessions={"code": {"harnesses": ["claude_code", "  "]}})), TEST_CATALOGUE
    ).result
    assert not result.ok
    assert any("`harnesses` entries must be non-empty strings" in e for e in result.errors)


def test_every_blank_and_duplicate_harnesses_entry_is_reported_not_just_the_first() -> None:
    entries = ["claude_code", " ", "", "opencode", "claude_code", "opencode"]
    result = Validator.of(GraphDoc.of(_doc(sessions={"code": {"harnesses": entries}})), TEST_CATALOGUE).result
    assert not result.ok
    assert any("entry 2 is blank" in e for e in result.errors)
    assert any("entry 3 is blank" in e for e in result.errors)
    assert any("duplicate `claude_code`" in e for e in result.errors)
    assert any("duplicate `opencode`" in e for e in result.errors)


def test_a_well_formed_harnesses_set_naming_a_harness_no_runner_holds_mints_successfully() -> None:
    # Fleet availability is never consulted here — the hub validates shape only.
    result = Validator.of(
        GraphDoc.of(_doc(sessions={"code": {"harnesses": ["no-such-harness"]}})), TEST_CATALOGUE
    ).result
    assert result.ok, result.errors


# Reification and the store round trip.
# --------------------------------------------------------------------------- #


def test_reify_carries_the_declarations_in_authored_order() -> None:
    doc = GraphDoc.of(_doc(sessions={"planning": {"effort": "high"}, "code": {}}))
    graph = Reification.of(doc, FixedClock(datetime(2026, 1, 1, tzinfo=UTC))).graph
    assert [s.name for s in graph.sessions] == ["planning", "code"]
    assert graph.session_by_name("planning") == SessionDecl(name="planning", effort="high")
    assert graph.session_by_name("nope") is None


def test_reify_carries_the_node_session_reference() -> None:
    doc = GraphDoc.of(_doc(sessions={"code": {}}, build_session="fresh:code"))
    graph = Reification.of(doc, FixedClock(datetime(2026, 1, 1, tzinfo=UTC))).graph
    build = graph.node_by_name("build")
    assert build is not None
    assert (build.session, build.session_source) == (SessionMode.FRESH, "code")


def _store() -> GraphStore:
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    tenant = TenantId("ten_A")
    with engine.begin() as conn:
        conn.execute(
            sa.insert(tenants).values(
                tenant_id=tenant, name=tenant, created_at=datetime(2026, 1, 1, tzinfo=UTC), created_by="usr_test"
            )
        )
    return GraphStore(scoped_connections(engine, tenant))


def test_mint_and_load_round_trip_the_declarations_identically() -> None:
    doc = GraphDoc.of(
        _doc(
            sessions={
                "planning": {"model": ["blizzard:advanced"], "effort": "high"},
                "code": {
                    "model": ["blizzard:basic", "gpt-5.3-codex"],
                    "rotate": {"max_context_tokens": 120000, "max_invocations": 30},
                    "harnesses": ["claude_code", "codex"],
                },
                "gate": {},
            },
            build_session="fresh:code",
        )
    )
    at = datetime(2026, 1, 1, tzinfo=UTC)
    graph = Reification.of(doc, FixedClock(at)).graph
    store = _store()
    store.mint(graph, definition_yaml=json.dumps(_doc()), at=at)

    loaded = store.get(graph.graph_id)

    assert loaded is not None
    assert loaded.sessions == graph.sessions


def test_a_graph_declaring_no_sessions_round_trips_to_an_empty_list() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    graph = Reification.of(GraphDoc.of(_doc()), FixedClock(at)).graph
    store = _store()
    store.mint(graph, definition_yaml="", at=at)

    loaded = store.get(graph.graph_id)

    assert loaded is not None
    assert loaded.sessions == []


@pytest.mark.parametrize(("value", "kind"), [(["high", "low"], "list"), ({"a": 1}, "map"), (True, "boolean")])
def test_an_effort_that_is_not_a_single_value_is_refused_naming_the_session_and_key(value: object, kind: str) -> None:
    with pytest.raises(GraphParseError, match=f"session 'code': `effort` must be a single value, got a {kind}"):
        GraphDoc.of(_doc(sessions={"code": {"effort": value}}))


def test_a_numeric_compaction_window_still_reads_as_text() -> None:
    doc = GraphDoc.of(_doc(sessions={"code": {"compaction_window": 400000}}))
    assert doc.sessions["code"].compaction_window == "400000"


def test_an_unknown_rotate_key_is_rejected_naming_the_key_and_the_recognised_ones() -> None:
    with pytest.raises(GraphParseError) as refused:
        GraphDoc.of(_doc(sessions={"code": {"rotate": {"max_context_token": 100000}}}))

    message = str(refused.value)
    assert message.startswith("session 'code' `rotate`: unknown key(s) max_context_token ")
    assert "['max_context_tokens', 'max_invocations', 'max_transcript_bytes']" in message


def test_the_unknown_session_key_message_reads_whole() -> None:
    with pytest.raises(GraphParseError) as refused:
        GraphDoc.of(_doc(sessions={"code": {"efort": "high"}}))

    assert str(refused.value) == (
        f"session 'code': unknown key(s) efort — this hub (Winter Fleet {__version__}) "
        f"recognizes only {sorted(SESSION_KNOWN_KEYS)}"
    )
