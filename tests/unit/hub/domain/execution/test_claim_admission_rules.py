"""Claim admission rules, pinned by value — no repository, no clock."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tests.support.scaffolding import make_graph
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.hub.domain.chunk.model import (
    CHUNK_VERB_LEGALITY,
    Chunk,
    ChunkFacts,
    ChunkVerb,
    DependencyEdge,
    PauseFact,
    RouteCreatedFact,
)
from winter_fleet.hub.domain.execution.claim import (
    ClaimAdmission,
    ClaimConflict,
    ClaimDeniedDependency,
    ClaimDeniedIncompatible,
    ClaimDeniedNotReady,
    ClaimDeniedPaused,
    ClaimDeniedTerminal,
    ClaimDeniedUnregistered,
    ClaimDeniedVersionRefused,
    ClaimService,
    RekeyDeniedNotHolder,
    RekeyDeniedTerminal,
    first_unmet_prerequisite,
    refuse_paused_runner,
    refuse_rekey,
    refuse_unserved_project,
)
from winter_fleet.hub.domain.graph.model import Choice, Edge, Node
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.runners.host import Host, HostWorkspace
from winter_fleet.hub.domain.runners.registration import (
    ClaimBar,
    RunnerBinding,
    RunnerCapability,
    RunnerRegistration,
    RunnerRetired,
    ServedEntry,
)
from winter_fleet.hub.domain.runners.route import Route

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_NON_TERMINAL = frozenset(ChunkStatus) - TERMINAL_STATUSES

_NODE = Node(
    node_id="nd_build",
    graph_id="gr_a",
    name="build",
    executor=Executor.RUNNER,
    prompt="p",
    checks=[],
    produces=[],
    session=SessionMode.FRESH,
    judged_by=JudgedBy.WORKER,
    retries_max=None,
    retries_exhausted=None,
    choices=[Choice("ch_ship", "ship", "")],
)
_GRAPH = make_graph(
    "gr_a", "work", entry_node_id="nd_build", nodes=[_NODE], edges=[Edge("nd_build", "ch_ship", "done")]
)
_PROJECT = ProjectId("proj_alpha")
_CHUNK = Chunk(chunk_id="chk_1", graph_id="gr_a", work_refs=[], minted_at=_T0, project_id=_PROJECT)
_READY = ChunkFacts(minted=True, promoted=True)
_REGISTERED = RunnerRegistration(
    runner_id="runner-a",
    name="runner-a",
    added_at=_T0,
    workspace_id="ws-a",
    registered_at=_T0,
    last_seen_at=_T0,
    hub_paused=False,
    capabilities=(RunnerCapability(harness_id="claude_code", default=True),),
    served=(ServedEntry("alpha", _PROJECT),),
)


def _admit(
    facts: ChunkFacts | None,
    *,
    route: Route | None = None,
    unmet: str | None = None,
    registration: RunnerRegistration | None = _REGISTERED,
) -> Node:
    return ClaimAdmission(_CHUNK, _GRAPH, facts).node(
        runner_id="runner-a",
        existing_route=route,
        unmet_prerequisite=unmet,
        registration=registration,
        host=None,
        workspace_id="ws-a",
    )


def _route(runner_id: str = "runner-b") -> Route:
    return Route(chunk_id="chk_1", runner_id=runner_id, workspace_id="ws-b", environment_ids=["e1"], created_at=_T0)


def _edge(prerequisite: str, dependent: str = "chk_1") -> DependencyEdge:
    return DependencyEdge(
        dependency_id=f"dep_{prerequisite}",
        dependent_chunk_id=dependent,
        prerequisite_chunk_id=prerequisite,
        declared_at=_T0,
        declared_by="op",
    )


# --- Verb legality -----------------------------------------------------------


def test_claim_is_legal_only_from_ready() -> None:
    assert CHUNK_VERB_LEGALITY[ChunkVerb.CLAIM] == frozenset({ChunkStatus.READY})


def test_requeue_is_legal_only_from_needs_human() -> None:
    assert CHUNK_VERB_LEGALITY[ChunkVerb.REQUEUE] == frozenset({ChunkStatus.NEEDS_HUMAN})


@pytest.mark.parametrize(
    "verb",
    [ChunkVerb.REKEY_ROUTE_TOKEN, ChunkVerb.READ_ENVELOPE, ChunkVerb.RESOLVE_DECISION, ChunkVerb.ANSWER_QUESTION],
)
def test_route_envelope_decision_and_question_verbs_are_refused_once_the_chunk_ends(verb: ChunkVerb) -> None:
    assert CHUNK_VERB_LEGALITY[verb] == _NON_TERMINAL


# --- Admission order ---------------------------------------------------------


def test_a_ready_chunk_lands_at_its_current_node() -> None:
    assert _admit(_READY) == _NODE


@pytest.mark.parametrize(
    ("facts", "status"),
    [
        (replace(_READY, stopped=True, stopped_at=_T0), ChunkStatus.STOPPED),
        (replace(_READY, operator_completed=True, operator_completed_at=_T0), ChunkStatus.DONE),
    ],
)
def test_an_ended_chunk_is_refused_as_terminal_even_while_a_route_is_held(
    facts: ChunkFacts, status: ChunkStatus
) -> None:
    with pytest.raises(ClaimDeniedTerminal) as refused:
        _admit(facts, route=_route())
    assert refused.value.status is status


_HELD = replace(_READY, routes_created=[RouteCreatedFact(created_at=_T0)])


@pytest.mark.parametrize(
    ("facts", "status"),
    [
        (replace(_HELD, stopped=True, stopped_at=_T0), ChunkStatus.STOPPED),
        (replace(_HELD, operator_completed=True, operator_completed_at=_T0), ChunkStatus.DONE),
    ],
)
def test_a_route_left_on_an_ended_chunk_is_not_rekeyed(facts: ChunkFacts, status: ChunkStatus) -> None:
    with pytest.raises(RekeyDeniedTerminal) as refused:
        refuse_rekey(_route(), facts, chunk_id="chk_1", runner_id="runner-b")
    assert (refused.value.chunk_id, refused.value.status) == ("chk_1", status)
    assert str(refused.value) == f"chunk chk_1 is {status.value}, its route confers no tenure"


def test_a_route_on_a_live_chunk_is_rekeyed() -> None:
    assert _HELD.status() is ChunkStatus.RUNNING
    refuse_rekey(_route(), _HELD, chunk_id="chk_1", runner_id="runner-b")


def test_rekey_judges_the_caller_not_the_observed_route_owner() -> None:
    with pytest.raises(RekeyDeniedNotHolder) as refused:
        refuse_rekey(_route("runner-b"), _HELD, chunk_id="chk_1", runner_id="runner-a")
    assert refused.value.holder == "runner-b"


def test_recovery_rekey_fences_a_replacement_route() -> None:
    current = replace(_route("runner-a"), route_id="route-new")
    with pytest.raises(RekeyDeniedNotHolder):
        refuse_rekey(current, _HELD, chunk_id="chk_1", runner_id="runner-a", expected_route_id="route-old")
    refuse_rekey(current, _HELD, chunk_id="chk_1", runner_id="runner-a")


def test_a_held_route_is_a_lost_race_before_the_status_window() -> None:
    with pytest.raises(ClaimConflict) as refused:
        _admit(ChunkFacts(minted=True), route=_route())
    assert refused.value.held_by_runner_id == "runner-b"


@pytest.mark.parametrize(
    ("facts", "status"),
    [
        (None, ChunkStatus.NOT_READY),
        (ChunkFacts(minted=True), ChunkStatus.NOT_READY),
        (replace(_READY, pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")]), ChunkStatus.PAUSED),
        (replace(_READY, routes_created=[RouteCreatedFact(created_at=_T0)]), ChunkStatus.RUNNING),
    ],
)
def test_a_chunk_that_is_not_ready_is_refused(facts: ChunkFacts | None, status: ChunkStatus) -> None:
    with pytest.raises(ClaimDeniedNotReady) as refused:
        _admit(facts)
    assert refused.value.status is status


def test_an_unmet_prerequisite_is_refused_after_the_status_window() -> None:
    with pytest.raises(ClaimDeniedDependency) as refused:
        _admit(_READY, unmet="chk_pre")
    assert refused.value.prerequisite_chunk_id == "chk_pre"
    with pytest.raises(ClaimDeniedNotReady):
        _admit(ChunkFacts(minted=True), unmet="chk_pre")


def test_a_retired_runner_is_refused() -> None:
    with pytest.raises(RunnerRetired) as refused:
        _admit(_READY, registration=replace(_REGISTERED, retired=True, retired_at=_T0, retired_by="op"))
    assert str(refused.value) == "runner runner-a is retired — claim refused; `reinstate` it first"


def test_a_runner_whose_capabilities_cannot_run_the_chunk_is_refused() -> None:
    withdrawn = replace(_REGISTERED, capabilities=(RunnerCapability(harness_id="claude_code", available=False),))
    with pytest.raises(ClaimDeniedIncompatible):
        _admit(_READY, registration=withdrawn)


def test_an_unregistered_runner_is_refused_before_any_chunk_refusal() -> None:
    ended = ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)
    with pytest.raises(ClaimDeniedUnregistered) as refused:
        _admit(_READY, registration=None)
    assert refused.value.runner_id == "runner-a"
    assert str(refused.value) == "runner runner-a is not registered at the hub"
    with pytest.raises(ClaimDeniedUnregistered):
        _admit(ChunkFacts(minted=True), registration=None)
    with pytest.raises(ClaimDeniedUnregistered):
        _admit(ended, registration=None)
    with pytest.raises(ClaimDeniedUnregistered):
        _admit(_READY, route=_route(), registration=None)


def test_a_retired_runner_is_refused_before_any_chunk_refusal() -> None:
    ended = ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)
    retired = replace(_REGISTERED, retired=True, retired_at=_T0, retired_by="op")
    with pytest.raises(RunnerRetired):
        _admit(ended, registration=retired)
    with pytest.raises(RunnerRetired):
        _admit(ChunkFacts(minted=True), registration=retired)
    with pytest.raises(RunnerRetired):
        _admit(_READY, unmet="chk_pre", registration=retired)


_VERSION_REFUSED = replace(
    _REGISTERED, reported_version="0.1.4", version_refusal=VersionRefusalReason.TOO_OLD, version_judged_at=_T0
)


def test_a_runner_refused_on_version_is_refused_before_any_chunk_refusal_in_both_gates() -> None:
    ended = ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)
    with pytest.raises(ClaimDeniedVersionRefused) as refused:
        _admit(ended, route=_route(), registration=_VERSION_REFUSED)
    assert refused.value.reason is VersionRefusalReason.TOO_OLD
    assert "0.1.4" in str(refused.value) and "too-old" in str(refused.value)
    with pytest.raises(ClaimDeniedVersionRefused):
        refuse_paused_runner(replace(_VERSION_REFUSED, hub_paused=True), runner_id="runner-a")


def test_unregistered_and_retired_are_judged_before_a_version_refusal() -> None:
    with pytest.raises(ClaimDeniedUnregistered):
        _admit(_READY, registration=replace(_VERSION_REFUSED, registered_at=None))
    with pytest.raises(RunnerRetired):
        _admit(_READY, registration=replace(_VERSION_REFUSED, retired=True, retired_at=_T0, retired_by="op"))


def test_a_runner_admitted_on_version_claims() -> None:
    admitted = replace(_REGISTERED, reported_version="0.3.0", version_judged_at=_T0)
    assert _admit(_READY, registration=admitted) == _NODE


def test_an_unmet_prerequisite_is_refused_before_a_capability_mismatch() -> None:
    withdrawn = replace(_REGISTERED, capabilities=(RunnerCapability(harness_id="claude_code", available=False),))
    with pytest.raises(ClaimDeniedDependency) as refused:
        _admit(_READY, unmet="chk_pre", registration=withdrawn)
    assert refused.value.prerequisite_chunk_id == "chk_pre"
    with pytest.raises(ClaimDeniedIncompatible):
        _admit(_READY, registration=withdrawn)


def test_a_capability_refusal_carries_the_capability_reason_and_no_project() -> None:
    withdrawn = replace(_REGISTERED, capabilities=(RunnerCapability(harness_id="claude_code", available=False),))
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit(_READY, registration=withdrawn)
    assert refused.value.reason is ClaimDenialReason.CAPABILITY
    assert refused.value.project_id is None
    assert str(refused.value) == "runner runner-a's capabilities no longer satisfy chunk chk_1"


def test_a_runner_not_serving_the_chunks_project_is_refused_naming_the_project() -> None:
    project = ProjectId("proj_alpha")
    elsewhere = replace(_REGISTERED, served=(ServedEntry("beta", ProjectId("proj_beta")), ServedEntry("gamma", None)))
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        refuse_unserved_project(elsewhere, chunk_id="chk_1", project_id=project)
    assert (refused.value.reason, refused.value.project_id) == (ClaimDenialReason.PROJECT, project)
    assert (refused.value.chunk_id, refused.value.runner_id) == ("chk_1", "runner-a")
    assert str(refused.value) == "runner runner-a does not serve project proj_alpha of chunk chk_1"


def test_a_runner_serving_nothing_is_refused_every_project() -> None:
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        refuse_unserved_project(replace(_REGISTERED, served=()), chunk_id="chk_1", project_id=_PROJECT)
    assert refused.value.reason is ClaimDenialReason.PROJECT


def test_a_runner_serving_the_chunks_project_passes_the_project_guard() -> None:
    refuse_unserved_project(_REGISTERED, chunk_id="chk_1", project_id=_PROJECT)


def test_an_unmet_prerequisite_is_refused_before_an_unserved_project() -> None:
    elsewhere = replace(_REGISTERED, served=(ServedEntry("beta", ProjectId("proj_beta")),))
    with pytest.raises(ClaimDeniedDependency):
        _admit(_READY, unmet="chk_pre", registration=elsewhere)
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit(_READY, registration=elsewhere)
    assert (refused.value.reason, refused.value.project_id) == (ClaimDenialReason.PROJECT, _PROJECT)


def test_an_unserved_project_is_refused_before_a_capability_mismatch() -> None:
    neither = replace(
        _REGISTERED, served=(), capabilities=(RunnerCapability(harness_id="claude_code", available=False),)
    )
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit(_READY, registration=neither)
    assert refused.value.reason is ClaimDenialReason.PROJECT


def test_a_registration_reporting_no_capabilities_is_refused() -> None:
    with pytest.raises(ClaimDeniedIncompatible):
        _admit(_READY, registration=replace(_REGISTERED, capabilities=()))


def test_a_registration_with_a_default_capability_is_admitted() -> None:
    assert _admit(_READY, registration=_REGISTERED) == _NODE


# --- Runner brake ------------------------------------------------------------


def test_a_paused_retired_or_unregistered_runner_is_refused_before_the_race() -> None:
    with pytest.raises(ClaimDeniedPaused):
        refuse_paused_runner(replace(_REGISTERED, hub_paused=True), runner_id="runner-a")
    with pytest.raises(RunnerRetired):
        refuse_paused_runner(replace(_REGISTERED, retired=True, retired_at=_T0, retired_by="op"), runner_id="runner-a")
    with pytest.raises(ClaimDeniedUnregistered) as refused:
        refuse_paused_runner(None, runner_id="runner-a")
    assert refused.value.runner_id == "runner-a"
    assert refuse_paused_runner(_REGISTERED, runner_id="runner-a") is _REGISTERED


def test_the_claim_bar_names_the_first_bar_in_the_order_the_claim_refuses_them() -> None:
    """Every bar stacked on one registration, then peeled off in the claim's order: the bar the predicate names is
    the refusal ``refuse_paused_runner`` raises."""
    stacked = replace(
        _VERSION_REFUSED,
        hub_paused=True,
        retired=True,
        retired_at=_T0,
        retired_by="op",
        registered_at=None,
    )
    order = [
        (ClaimBar.UNREGISTERED, ClaimDeniedUnregistered, stacked),
        (ClaimBar.RETIRED, RunnerRetired, replace(stacked, registered_at=_T0)),
        (ClaimBar.VERSION_REFUSED, ClaimDeniedVersionRefused, replace(stacked, registered_at=_T0, retired=False)),
        (
            ClaimBar.PAUSED,
            ClaimDeniedPaused,
            replace(stacked, registered_at=_T0, retired=False, version_refusal=None),
        ),
    ]
    for bar, refusal, registration in order:
        assert registration.claim_bar() is bar
        with pytest.raises(refusal):
            refuse_paused_runner(registration, runner_id="runner-a")
    assert _REGISTERED.claim_bar() is None


# --- Prerequisites -----------------------------------------------------------


def test_the_first_unmet_prerequisite_is_the_earliest_declared_edge_not_done() -> None:
    done = ChunkFacts(minted=True, operator_completed=True, operator_completed_at=_T0)
    edges = [_edge("chk_done"), _edge("chk_other", dependent="chk_2"), _edge("chk_open"), _edge("chk_absent")]
    facts = {"chk_done": done, "chk_open": ChunkFacts(minted=True)}

    assert first_unmet_prerequisite("chk_1", edges, facts) == "chk_open"
    assert first_unmet_prerequisite("chk_1", [_edge("chk_absent")], facts) == "chk_absent"
    assert first_unmet_prerequisite("chk_1", [_edge("chk_done")], facts) is None
    assert first_unmet_prerequisite("chk_1", [], facts) is None


class _RegistryOf:
    """Only ``get_runner`` is live — the pre-lock peek."""

    def __init__(self, registration: RunnerRegistration | None) -> None:
        self._registration = registration

    def get_runner(self, runner_id: str, *, transaction: object = None) -> RunnerRegistration | None:
        return self._registration


class _UnenterableTransactions:
    @contextmanager
    def begin(self) -> Generator[object]:
        raise AssertionError("the claim entered the lock for a runner refused on its own standing")
        yield


def _service_over(registration: RunnerRegistration | None) -> ClaimService:
    return ClaimService(
        route=cast(Any, None),
        artifacts=cast(Any, None),
        graphs=cast(Any, None),
        registry=cast(Any, _RegistryOf(registration)),
        hosts=cast(Any, None),
        retired=cast(Any, None),
        transactions=cast(Any, _UnenterableTransactions()),
        records=cast(Any, None),
        facts=cast(Any, None),
        dependencies=cast(Any, None),
        targets=cast(Any, None),
        clock=cast(Any, None),
        label=cast(Any, None),
    )


def test_a_paused_runner_is_refused_on_the_claim_path_before_any_chunk_check() -> None:
    # Every chunk check (ended, held, not ready, prerequisite, capability) runs inside the lock; the
    # lock is unenterable here, so the paused refusal is the runner's own, ahead of all of them.
    paused = replace(_REGISTERED, hub_paused=True)
    with pytest.raises(ClaimDeniedPaused):
        _service_over(paused).claim(_CHUNK, _GRAPH, runner_id="runner-a", workspace_id="ws-a", environment_ids=["e1"])


def test_an_unregistered_runner_is_refused_on_the_claim_path_before_any_chunk_check() -> None:
    with pytest.raises(ClaimDeniedUnregistered):
        _service_over(None).claim(_CHUNK, _GRAPH, runner_id="runner-a", workspace_id="ws-a", environment_ids=["e1"])


def test_a_retired_runner_is_refused_before_the_claim_lock_is_entered() -> None:
    retired = replace(_REGISTERED, retired=True, retired_at=_T0, retired_by="op")
    service = ClaimService(
        route=cast(Any, None),
        artifacts=cast(Any, None),
        graphs=cast(Any, None),
        registry=cast(Any, _RegistryOf(retired)),
        hosts=cast(Any, None),
        retired=cast(Any, None),
        transactions=cast(Any, _UnenterableTransactions()),
        records=cast(Any, None),
        facts=cast(Any, None),
        dependencies=cast(Any, None),
        targets=cast(Any, None),
        clock=cast(Any, None),
        label=cast(Any, None),
    )
    with pytest.raises(RunnerRetired) as refused:
        service.claim(_CHUNK, _GRAPH, runner_id="runner-a", workspace_id="ws-a", environment_ids=["e1"])
    assert refused.value.runner_id == "runner-a"
    assert str(refused.value) == "runner runner-a is retired — claim refused; `reinstate` it first"


# --- The binding refusal's slot ---------------------------------------------------

_HOST = Host(
    host_id="hs_1",
    name="box",
    added_at=_T0,
    registered_at=_T0,
    workspaces=(HostWorkspace("ws-a"),),
    subscriptions=(),
)
_BOUND = replace(
    _REGISTERED, host_id="hs_1", bindings=(RunnerBinding("alpha", "ws-a"),), capabilities=_REGISTERED.capabilities
)


def _admit_through(registration: RunnerRegistration, host: Host | None, workspace_id: str) -> Node:
    return ClaimAdmission(_CHUNK, _GRAPH, _READY).node(
        runner_id="runner-a",
        existing_route=None,
        unmet_prerequisite=None,
        registration=registration,
        host=host,
        workspace_id=workspace_id,
    )


def test_a_claim_through_the_bound_reported_workspace_is_admitted() -> None:
    assert _admit_through(_BOUND, _HOST, "ws-a") is not None


def test_a_claim_through_another_workspace_is_refused_as_binding() -> None:
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit_through(_BOUND, _HOST, "ws-b")
    assert (refused.value.reason, refused.value.project_id) == (ClaimDenialReason.BINDING, _PROJECT)


def test_a_claim_through_a_workspace_the_host_no_longer_reports_is_refused_as_binding() -> None:
    gone = replace(_HOST, workspaces=())
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit_through(_BOUND, gone, "ws-a")
    assert refused.value.reason is ClaimDenialReason.BINDING


def test_an_unserved_project_is_refused_as_project_before_the_binding() -> None:
    unserved = replace(_BOUND, served=())
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit_through(unserved, _HOST, "ws-b")
    assert refused.value.reason is ClaimDenialReason.PROJECT


def test_a_binding_defect_is_refused_before_the_capability() -> None:
    incapable = replace(_BOUND, capabilities=())
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit_through(incapable, _HOST, "ws-b")
    assert refused.value.reason is ClaimDenialReason.BINDING


# --- What each refusal carries -------------------------------------------------


def _admit_as_caller(facts: ChunkFacts | None, *, unmet: str | None = None, registration: RunnerRegistration) -> Node:
    """Admit with a caller runner id distinct from the registration's, so a refusal shows which it carries."""
    return ClaimAdmission(_CHUNK, _GRAPH, facts).node(
        runner_id="runner-caller",
        existing_route=None,
        unmet_prerequisite=unmet,
        registration=registration,
        host=None,
        workspace_id="ws-a",
    )


def test_the_terminal_not_ready_and_dependency_refusals_carry_the_claimed_chunk() -> None:
    ended = replace(_READY, stopped=True, stopped_at=_T0)
    with pytest.raises(ClaimDeniedTerminal) as terminal:
        _admit_as_caller(ended, registration=_REGISTERED)
    with pytest.raises(ClaimDeniedNotReady) as not_ready:
        _admit_as_caller(ChunkFacts(minted=True), registration=_REGISTERED)
    with pytest.raises(ClaimDeniedDependency) as dependency:
        _admit_as_caller(_READY, unmet="chk_pre", registration=_REGISTERED)

    assert (terminal.value.chunk_id, not_ready.value.chunk_id, dependency.value.chunk_id) == ("chk_1",) * 3


def test_an_unserved_project_refusal_carries_the_claimed_chunk_and_the_registered_runner() -> None:
    elsewhere = replace(_REGISTERED, served=(ServedEntry("beta", ProjectId("proj_beta")),))
    with pytest.raises(ClaimDeniedIncompatible) as refused:
        _admit_as_caller(_READY, registration=elsewhere)

    assert (refused.value.chunk_id, refused.value.runner_id) == ("chk_1", "runner-a")


def test_unregistered_and_capability_refusals_carry_the_calling_runner() -> None:
    withdrawn = replace(_REGISTERED, capabilities=(RunnerCapability(harness_id="claude_code", available=False),))
    with pytest.raises(ClaimDeniedIncompatible) as incapable:
        _admit_as_caller(_READY, registration=withdrawn)
    with pytest.raises(ClaimDeniedUnregistered) as unregistered:
        _admit_as_caller(_READY, registration=replace(_REGISTERED, registered_at=None))

    assert (incapable.value.chunk_id, incapable.value.runner_id) == ("chk_1", "runner-caller")
    assert unregistered.value.runner_id == "runner-caller"
