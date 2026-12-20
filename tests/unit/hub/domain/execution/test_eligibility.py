"""Capability-matched acquisition (unit tier) — the eligibility walk agrees with
:class:`EffectiveSession` and mirrors ``HarnessSelector``'s gate over a static snapshot."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, MigrationFact, RestartFact, TransitionFact, WorkRef
from winter_fleet.hub.domain.execution import eligibility
from winter_fleet.hub.domain.execution.eligibility import EligibilityCheck
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL, Edge, Graph, Node, SessionDecl
from winter_fleet.hub.domain.operations.queue import (
    MatchedEntry,
    MatchedWalk,
    PassedReason,
    claim_order,
    queue_match_policy,
    select_matched_entry,
    walk_matched_entries,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.runners.registration import RunnerCapability
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.order import Placed, UrgencyOrder


def _node(
    name: str,
    *,
    executor: Executor = Executor.RUNNER,
    session: SessionMode = SessionMode.FRESH,
    session_source: str | None = None,
) -> Node:
    return Node(
        node_id=f"nd_{name}",
        graph_id="gr_1",
        name=name,
        executor=executor,
        prompt=None,
        checks=[],
        produces=[],
        session=session,
        judged_by=JudgedBy.WORKER,
        retries_max=None,
        retries_exhausted=None,
        session_source=session_source,
    )


def _edge(from_name: str, to_node_name: str, *, target_graph: str | None = None) -> Edge:
    return Edge(
        from_node_id=f"nd_{from_name}",
        choice_id=f"cho_{from_name}_{to_node_name}",
        to_node_name=to_node_name,
        target_graph=target_graph,
    )


def _graph(nodes: list[Node], edges: list[Edge] | None = None, *, sessions: list[SessionDecl] | None = None) -> Graph:
    return Graph(
        graph_id="gr_1",
        name="t",
        entry_node_id=nodes[0].node_id,
        nodes=nodes,
        edges=edges or [],
        created_at=datetime(2026, 7, 13, tzinfo=UTC),
        sessions=sessions or [],
    )


_PROJECT = ProjectId("proj_1")


def _chunk(
    *,
    default_model: list[str] | None = None,
    default_effort: str | None = None,
    default_harnesses: list[str] | None = None,
) -> Chunk:
    return Chunk(
        chunk_id="ch_1",
        graph_id="gr_1",
        work_refs=[WorkRef(source="default", ref="1")],
        minted_at=datetime(2026, 7, 13, tzinfo=UTC),
        default_model=default_model or [],
        default_effort=default_effort,
        default_harnesses=default_harnesses or [],
        project_id=_PROJECT,
    )


def _capability(
    harness_id: str,
    *,
    tiers: tuple[str, ...] = (),
    supported_models: tuple[str, ...] = (),
    default: bool = False,
    available: bool = True,
) -> RunnerCapability:
    return RunnerCapability(
        harness_id=harness_id, tiers=tiers, supported_models=supported_models, default=default, available=available
    )


# --- The reachability walk: branches, a cycle, and the two kinds of stop ---


def _walk_graph(*, unsatisfiable_session: str | None = None) -> Graph:
    """A branching graph with a cycle, a hub node in the middle of a path, and two decoy
    nodes literally named after the terminal sentinel and a cross-graph target — reachable
    only if the walk wrongly resolves past the edges that should stop it. Every real
    session but ``unsatisfiable_session`` declares ``h_ok``; that one declares
    ``h_missing``, which no capability in these tests ever reports."""
    nodes = [
        _node("start", session_source="sess_start"),
        _node("hub_mid", executor=Executor.HUB, session_source="sess_hub_mid"),
        _node("deep", session_source="sess_deep"),
        _node("branch_a", session_source="sess_branch_a"),
        _node("cyc1", session_source="sess_cyc1"),
        _node("cyc2", session_source="sess_cyc2"),
        _node("done", session_source="sess_decoy"),  # named after RESERVED_TERMINAL
        _node("other", session_source="sess_decoy"),  # named after a cross-graph target
    ]
    edges = [
        _edge("start", "hub_mid"),
        _edge("start", "branch_a"),
        _edge("hub_mid", "deep"),
        _edge("branch_a", "cyc1"),
        _edge("cyc1", "cyc2"),
        _edge("cyc2", "cyc1"),  # cycles back — must not loop forever or revisit
        _edge("deep", RESERVED_TERMINAL),  # stops here; the "done"-named node above is a decoy
        _edge("deep", "other", target_graph="other"),  # stops here too; cross-graph
    ]
    sessions = [
        SessionDecl(name=name, harnesses=["h_missing" if name == unsatisfiable_session else "h_ok"])
        for name in ("sess_start", "sess_hub_mid", "sess_deep", "sess_branch_a", "sess_cyc1", "sess_cyc2", "sess_decoy")
    ]
    return _graph(nodes, edges, sessions=sessions)


def test_the_walk_succeeds_when_every_reachable_lineage_resolves_and_ignores_the_decoys() -> None:
    graph = _walk_graph()
    start = graph.node_by_name("start")
    assert start is not None
    check = EligibilityCheck(_chunk(), graph, start, [_capability("h_ok")])

    # True even though the decoys and the hub node all declare an unresolvable session —
    # a correct walk never reaches the decoys nor evaluates the hub node's own session.
    assert check.eligible


@pytest.mark.parametrize(
    ("unsatisfiable_session", "expect_eligible"),
    [
        ("sess_branch_a", False),  # reached via the first branch
        ("sess_cyc2", False),  # reached only by walking past the cycle's first member
        ("sess_deep", False),  # reached only by walking through the hub node
        ("sess_hub_mid", True),  # a hub node's own declared session is never evaluated
    ],
)
def test_every_runner_node_on_the_walk_is_evaluated_but_a_hub_node_is_only_traversed(
    unsatisfiable_session: str, expect_eligible: bool
) -> None:
    graph = _walk_graph(unsatisfiable_session=unsatisfiable_session)
    start = graph.node_by_name("start")
    assert start is not None
    check = EligibilityCheck(_chunk(), graph, start, [_capability("h_ok")])

    assert check.eligible is expect_eligible


# --- Agreement with EffectiveSession.of's precedence ---


def test_a_declared_harness_set_outranks_the_chunk_default() -> None:
    node = _node("code", session_source="code")
    decl = SessionDecl(name="code", harnesses=["claude"])
    chunk = _chunk(default_harnesses=["claude", "codex"])
    graph = _graph([node], sessions=[decl])

    # The chunk default includes "codex", but the declaration replaces it wholesale.
    assert not EligibilityCheck(chunk, graph, node, [_capability("codex")]).eligible
    assert EligibilityCheck(chunk, graph, node, [_capability("claude")]).eligible


def test_a_bare_fresh_lineage_takes_the_chunk_default_harnesses() -> None:
    node = _node("build", session=SessionMode.FRESH)
    chunk = _chunk(default_harnesses=["claude", "codex"])
    graph = _graph([node])

    assert EligibilityCheck(chunk, graph, node, [_capability("codex")]).eligible


def test_a_bare_resume_lineage_takes_the_chunk_default_harnesses() -> None:
    node = _node("build", session=SessionMode.RESUME)
    chunk = _chunk(default_harnesses=["claude", "codex"])
    graph = _graph([node])

    assert EligibilityCheck(chunk, graph, node, [_capability("codex")]).eligible


def test_a_resume_node_name_target_takes_the_chunk_default_harnesses() -> None:
    # `resume:<node>` names another node, not a `sessions:` pool member, so
    # it carries no declaration of its own even though the graph declares an unrelated one.
    node = _node("code", session_source="build")
    chunk = _chunk(default_harnesses=["claude", "codex"])
    graph = _graph([node], sessions=[SessionDecl(name="code")])

    assert EligibilityCheck(chunk, graph, node, [_capability("codex")]).eligible


# --- An unconstrained bare lineage looks for the runner's own default binding ---


def test_an_unconstrained_bare_lineage_is_satisfied_by_a_default_capability() -> None:
    node = _node("build")
    graph = _graph([node])

    assert EligibilityCheck(_chunk(), graph, node, [_capability("claude", default=True)]).eligible


@pytest.mark.parametrize("capabilities", [[], [_capability("claude", default=False)]])
def test_an_unconstrained_bare_lineage_is_unsatisfied_without_a_default_capability(
    capabilities: list[RunnerCapability],
) -> None:
    node = _node("build")
    graph = _graph([node])

    assert not EligibilityCheck(_chunk(), graph, node, capabilities).eligible


# --- An unavailable capability satisfies no lineage ---


def test_a_named_harness_lineage_is_unsatisfied_by_an_unavailable_capability() -> None:
    node = _node("code", session_source="code")
    decl = SessionDecl(name="code", harnesses=["claude"])
    chunk = _chunk()
    graph = _graph([node], sessions=[decl])

    assert not EligibilityCheck(chunk, graph, node, [_capability("claude", available=False)]).eligible


def test_an_unconstrained_bare_lineage_is_unsatisfied_by_an_unavailable_default_capability() -> None:
    node = _node("build")
    graph = _graph([node])

    assert not EligibilityCheck(_chunk(), graph, node, [_capability("claude", default=True, available=False)]).eligible


# --- Mixed requirements across two reachable lineages on the same snapshot ---


def test_two_lineages_demanding_different_harnesses_are_satisfied_by_different_capabilities() -> None:
    start = _node("start", executor=Executor.HUB)
    a = _node("a", session_source="code_a")
    b = _node("b", session_source="code_b")
    graph = _graph(
        [start, a, b],
        [_edge("start", "a"), _edge("start", "b")],
        sessions=[SessionDecl(name="code_a", harnesses=["claude"]), SessionDecl(name="code_b", harnesses=["codex"])],
    )
    chunk = _chunk()

    assert EligibilityCheck(chunk, graph, start, [_capability("claude"), _capability("codex")]).eligible
    # Missing "codex" leaves `b`'s lineage unsatisfiable, which sinks the whole verdict.
    assert not EligibilityCheck(chunk, graph, start, [_capability("claude")]).eligible


# --- The harness-order gate, mirroring HarnessSelector.select against a static snapshot ---

#: (id, harnesses, model preference, capabilities, expected satisfied)
_GATE_SCENARIOS: list[tuple[str, list[str], list[str], list[RunnerCapability], bool]] = [
    (
        "a-multi-member-set-skips-a-tier-mismatch",
        ["h1", "h2"],
        ["t"],
        [_capability("h1", tiers=())],  # h2 is not reported at all
        False,
    ),
    (
        "a-one-member-set-turns-the-tier-gate-off",
        ["h1"],
        ["t"],
        [_capability("h1", tiers=())],  # the same tier-less binding, but nothing else to prefer
        True,
    ),
    (
        "a-one-member-set-with-an-authored-tier-still-gates",
        ["h1"],
        ["blizzard:frontier"],
        [_capability("h1", tiers=())],  # the sole binding advertises no tiers at all
        False,
    ),
    (
        "an-empty-model-preference-gates-nothing",
        ["h1", "h2"],
        [],
        [_capability("h1", tiers=())],
        True,
    ),
    (
        "no-capability-advertises-the-preferred-tier",
        ["h1", "h2"],
        ["t_missing"],
        [_capability("h1", tiers=("t_other",)), _capability("h2", tiers=("t_other2",))],
        False,
    ),
    (
        "harness-order-wins-over-tier-preference-order",
        ["h1", "h2"],
        ["t_second_pref", "t_first_pref"],
        # h1 matches only the second-preferred tier and h2 the first-preferred one, but
        # h1 is checked first and already resolves — harness order decides, not tier rank.
        [_capability("h1", tiers=("t_second_pref",)), _capability("h2", tiers=("t_first_pref",))],
        True,
    ),
    (
        "a-native-only-multi-harness-session-matches-a-supported-pattern",
        ["h1", "h2"],
        ["opus", "openai/gpt-5"],
        [_capability("h1", supported_models=("claude-*",)), _capability("h2", supported_models=("openai/*",))],
        True,
    ),
    (
        "a-native-only-multi-harness-session-matching-no-pattern-is-ineligible",
        ["h1", "h2"],
        ["gemini/pro"],
        [_capability("h1", supported_models=("claude-*",)), _capability("h2", supported_models=("openai/*",))],
        False,
    ),
    (
        "a-capability-with-no-patterns-falls-back-to-tiers-only",
        ["h1", "h2"],
        ["opus"],
        [_capability("h1", tiers=("t_other",)), _capability("h2")],
        False,
    ),
    (
        "a-wildcard-pattern-does-not-satisfy-an-authored-tier",
        ["h1"],
        ["blizzard:frontier"],
        [_capability("h1", supported_models=("*",))],
        False,
    ),
]


@pytest.mark.parametrize(
    ("harnesses", "model", "capabilities", "expected"),
    [scenario[1:] for scenario in _GATE_SCENARIOS],
    ids=[scenario[0] for scenario in _GATE_SCENARIOS],
)
def test_the_harness_gate_agrees_with_harness_selector(
    harnesses: list[str], model: list[str], capabilities: list[RunnerCapability], expected: bool
) -> None:
    node = _node("code", session_source="code")
    decl = SessionDecl(name="code", harnesses=harnesses, model=model)
    graph = _graph([node], sessions=[decl])

    assert EligibilityCheck(_chunk(), graph, node, capabilities).eligible is expected


# --- No repository, clock, or framework import ---


def test_holds_no_repository_clock_or_framework_import() -> None:
    tree = ast.parse(Path(eligibility.__file__).read_text())
    banned_modules = ("sqlalchemy", "httpx2", "fastapi", "store", "api")
    banned_names = {"IReadGraphRepository", "IWriteGraphRepository", "IClock"}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                assert alias.name.split(".")[0] not in banned_modules
        elif isinstance(stmt, ast.ImportFrom):
            module_parts = (stmt.module or "").split(".")
            assert not set(module_parts) & set(banned_modules)
            assert not {alias.name for alias in stmt.names} & banned_names


# --- Peek and claim agree with the predicate ---

_BUILD = _node("build")
_RUNNERLESS = _node("ship", executor=Executor.HUB)
_DECLARED = _node("build", session_source="code")


def _agreement_rows() -> list[tuple[str, Graph, Chunk, list[RunnerCapability], bool]]:
    one = _graph([_BUILD])
    named = _graph([_DECLARED], sessions=[SessionDecl("code", harnesses=["special-harness"])])
    no_runner = _graph([_RUNNERLESS])
    return [
        ("empty", one, _chunk(), [], False),
        ("matching", one, _chunk(), [_capability("claude", default=True)], True),
        ("non-matching harness", one, _chunk(default_harnesses=["special-harness"]), [_capability("claude")], False),
        ("unavailable", one, _chunk(), [_capability("claude", default=True, available=False)], False),
        ("empty, no runner node", no_runner, _chunk(), [], False),
        ("named session unmet", named, _chunk(), [_capability("claude", default=True)], False),
        ("named session met", named, _chunk(), [_capability("special-harness")], True),
    ]


_AgreementRow = tuple[str, Graph, Chunk, list[RunnerCapability], bool]


@pytest.mark.parametrize("row", _agreement_rows(), ids=lambda row: row[0])
def test_the_predicate_the_matched_peek_and_claim_admission_agree(row: _AgreementRow) -> None:
    from winter_fleet.hub.domain.chunk.model import ChunkFacts
    from winter_fleet.hub.domain.execution.claim import ClaimAdmission, ClaimDeniedIncompatible
    from winter_fleet.hub.domain.operations.queue import select_matched_entry
    from winter_fleet.hub.domain.runners.registration import RunnerRegistration, ServedEntry

    _, graph, chunk, capabilities, expected = row
    node = graph.node_by_id(graph.entry_node_id)
    assert node is not None
    facts = ChunkFacts(minted=True, promoted=True)
    now = datetime(2026, 7, 13, tzinfo=UTC)
    registration = RunnerRegistration(
        runner_id="r1",
        name="r1",
        added_at=now,
        workspace_id="w1",
        registered_at=now,
        last_seen_at=now,
        hub_paused=False,
        capabilities=tuple(capabilities),
        served=(ServedEntry(_PROJECT, _PROJECT),),
    )

    eligible = EligibilityCheck(chunk, graph, node, capabilities).eligible
    peeked = select_matched_entry(
        [chunk],
        served={_PROJECT},
        graphs={graph.graph_id: graph},
        facts={chunk.chunk_id: facts},
        capabilities=capabilities,
        blocked={},
        policy=QueueMatchPolicy.PASS_OVER,
    )
    try:
        ClaimAdmission(chunk, graph, facts).node(
            runner_id="r1",
            existing_route=None,
            unmet_prerequisite=None,
            registration=registration,
            host=None,
            workspace_id="ws-a",
        )
        claimable = True
    except ClaimDeniedIncompatible:
        claimable = False

    assert (eligible, peeked is not None, claimable) == (expected, expected, expected)


# --- The matched peek judges the chunk's current node, not its entry node ---

_MOVED_AT = datetime(2026, 7, 14, tzinfo=UTC)


def _moved_graph() -> Graph:
    """An entry node the ``h_ok`` capability can work and an unconnected node it cannot — the
    walk from either never reaches the other, so only the node judged decides eligibility."""
    return _graph(
        [_node("entry", session_source="sess_ok"), _node("moved", session_source="sess_bad")],
        sessions=[
            SessionDecl(name="sess_ok", harnesses=["h_ok"]),
            SessionDecl(name="sess_bad", harnesses=["h_missing"]),
        ],
    )


def _peek(facts: dict[str, ChunkFacts]) -> MatchedEntry | None:
    graph = _moved_graph()
    return select_matched_entry(
        [_chunk()],
        served={_PROJECT},
        graphs={graph.graph_id: graph},
        facts=facts,
        capabilities=[_capability("h_ok")],
        blocked={},
        policy=QueueMatchPolicy.PASS_OVER,
    )


@pytest.mark.parametrize(
    "facts",
    [{}, {"ch_1": ChunkFacts(minted=True, promoted=True)}, {"ch_other": ChunkFacts(minted=True)}],
    ids=["no-facts", "unmoved", "facts-of-another-chunk"],
)
def test_a_chunk_without_a_movement_is_peeked_by_its_entry_node(facts: dict[str, ChunkFacts]) -> None:
    assert _peek(facts) == MatchedEntry(chunk=_chunk(), position=0)


@pytest.mark.parametrize(
    "moved",
    [
        ChunkFacts(minted=True, transitions=[TransitionFact("nd_moved", Executor.RUNNER, 1, _MOVED_AT)]),
        ChunkFacts(
            minted=True,
            migrations=[
                MigrationFact(
                    from_node_id="nd_entry",
                    from_graph_id="gr_0",
                    to_graph_id="gr_1",
                    landed_node_id="nd_moved",
                    choice_name=None,
                    model=None,
                    epoch=1,
                    recorded_at=_MOVED_AT,
                )
            ],
        ),
        ChunkFacts(minted=True, restarts=[RestartFact("nd_moved", "nd_entry", "gr_1", 1, _MOVED_AT)]),
    ],
    ids=["transition", "migration", "restart"],
)
def test_a_moved_chunk_is_peeked_by_the_node_it_moved_to(moved: ChunkFacts) -> None:
    assert _peek({"ch_1": moved}) is None


def test_a_chunk_moved_to_a_node_its_graph_lacks_is_passed_over() -> None:
    gone = ChunkFacts(minted=True, transitions=[TransitionFact("nd_gone", Executor.RUNNER, 1, _MOVED_AT)])
    assert _peek({"ch_1": gone}) is None


# --- Hold scoped to a project ---

_OTHER = ProjectId("proj_2")


def _hold_scan(*, per_project: bool) -> list[str]:
    """A blocked head of ``proj_1`` ranked ahead of a later ``proj_1`` chunk and a ``proj_2`` chunk, under hold."""
    graph = _graph([_BUILD])
    chunks = [
        replace(_chunk(), chunk_id="ch_a1"),
        replace(_chunk(), chunk_id="ch_a2"),
        replace(_chunk(), chunk_id="ch_b1", project_id=_OTHER),
    ]
    picked = select_matched_entry(
        chunks,
        served={_PROJECT, _OTHER},
        graphs={graph.graph_id: graph},
        facts={c.chunk_id: ChunkFacts(minted=True, promoted=True) for c in chunks},
        capabilities=[_capability("claude", default=True)],
        blocked={"ch_a1": ["ch_pre"]},
        policy=QueueMatchPolicy.HOLD,
        hold_per_project=per_project,
    )
    return [] if picked is None else [picked.chunk.chunk_id]


def test_a_per_project_hold_stops_only_the_project_of_an_unusable_entry() -> None:
    assert _hold_scan(per_project=True) == ["ch_b1"]


def test_a_global_hold_stops_the_scan_at_an_unusable_head() -> None:
    assert _hold_scan(per_project=False) == []


def test_a_per_project_hold_never_offers_a_later_entry_of_the_stopped_project() -> None:
    graph = _graph([_BUILD])
    chunks = [replace(_chunk(), chunk_id="ch_a1"), replace(_chunk(), chunk_id="ch_a2")]
    picked = select_matched_entry(
        chunks,
        served={_PROJECT},
        graphs={graph.graph_id: graph},
        facts={c.chunk_id: ChunkFacts(minted=True, promoted=True) for c in chunks},
        capabilities=[_capability("claude", default=True)],
        blocked={"ch_a1": ["ch_pre"]},
        policy=QueueMatchPolicy.HOLD,
        hold_per_project=True,
    )
    assert picked is None


def test_a_peek_policy_this_build_does_not_know_reads_as_pass_over() -> None:
    assert queue_match_policy(QueueMatchPolicy.HOLD) is QueueMatchPolicy.HOLD
    assert queue_match_policy(QueueMatchPolicy.PASS_OVER) is QueueMatchPolicy.PASS_OVER
    assert queue_match_policy(Unrecognized("some-future-value")) is QueueMatchPolicy.PASS_OVER


# --- Claim order and the walk's trace ---


def _urgent(chunk_id: str, urgency: str | None, *, project: ProjectId = _PROJECT) -> Chunk:
    return replace(
        _chunk(),
        chunk_id=chunk_id,
        project_id=project,
        urgency_id=None if urgency is None else UrgencyId(urgency),
    )


def _order(*slugs: str, retired: tuple[str, ...] = ()) -> UrgencyOrder:
    return UrgencyOrder.of(
        [Placed(UrgencyId(f"urg_{s}"), s, float(i), retired=s in retired) for i, s in enumerate(slugs)], seq=1
    )


def _walk(
    chunks: list[Chunk],
    *,
    blocked: dict[str, list[str]] | None = None,
    policy: QueueMatchPolicy = QueueMatchPolicy.PASS_OVER,
    served: set[str] | None = None,
    per_project: bool = False,
) -> MatchedWalk:
    graph = _graph([_BUILD])
    return walk_matched_entries(
        chunks,
        served=served or {_PROJECT},
        graphs={graph.graph_id: graph},
        facts={c.chunk_id: ChunkFacts(minted=True, promoted=True) for c in chunks},
        capabilities=[_capability("claude", default=True)],
        blocked=blocked or {},
        policy=policy,
        hold_per_project=per_project,
    )


def test_claim_order_groups_by_urgency_place_and_keeps_rank_within_a_group() -> None:
    ranked = [
        _urgent("a", "urg_standard"),
        _urgent("b", "urg_standard"),
        _urgent("c", "urg_urgent"),
        _urgent("d", "urg_urgent"),
    ]
    ordered = claim_order(ranked, _order("urgent", "standard"))
    assert [c.chunk_id for c in ordered] == ["c", "d", "a", "b"]


def test_claim_order_with_one_urgency_is_rank_order() -> None:
    ranked = [_urgent(i, "urg_standard") for i in "abcd"]
    assert claim_order(ranked, _order("standard")) == ranked


def test_reordering_the_set_reorders_claim_order() -> None:
    ranked = [_urgent("a", "urg_standard"), _urgent("c", "urg_urgent")]
    assert [c.chunk_id for c in claim_order(ranked, _order("urgent", "standard"))] == ["c", "a"]
    assert [c.chunk_id for c in claim_order(ranked, _order("standard", "urgent"))] == ["a", "c"]


def test_claim_order_sorts_a_chunk_without_a_live_urgency_last_and_keeps_it() -> None:
    ranked = [_urgent("a", None), _urgent("b", "urg_gone"), _urgent("c", "urg_urgent")]
    ordered = claim_order(ranked, _order("urgent", "gone", retired=("gone",)))
    assert [c.chunk_id for c in ordered] == ["c", "a", "b"]


def test_pass_over_steps_past_a_blocked_urgent_chunk_then_down_a_group() -> None:
    chunks = [_urgent("u1", "urg_urgent"), _urgent("u2", "urg_urgent"), _urgent("s1", "urg_standard")]
    ordered = claim_order(chunks, _order("urgent", "standard"))
    walk = _walk(ordered, blocked={"u1": ["pre_1", "pre_2"], "u2": ["pre_3"]})
    assert walk.choice == MatchedEntry(chunk=chunks[2], position=2)
    assert [(p.chunk.chunk_id, p.reason, p.prerequisite, p.prerequisite_count) for p in walk.passed] == [
        ("u1", PassedReason.BLOCKED, "pre_1", 2),
        ("u2", PassedReason.BLOCKED, "pre_3", 1),
    ]


def test_hold_stops_at_a_blocked_urgent_chunk_and_per_project_hold_goes_on_to_others() -> None:
    chunks = [_urgent("u1", "urg_urgent"), _urgent("s1", "urg_standard"), _urgent("o1", "urg_standard", project=_OTHER)]
    held = _walk(chunks, blocked={"u1": ["p"]}, policy=QueueMatchPolicy.HOLD, served={_PROJECT, _OTHER})
    assert held.choice is None
    assert [p.chunk.chunk_id for p in held.passed] == ["u1"]
    per_project = _walk(
        chunks, blocked={"u1": ["p"]}, policy=QueueMatchPolicy.HOLD, served={_PROJECT, _OTHER}, per_project=True
    )
    assert per_project.choice is not None and per_project.choice.chunk.chunk_id == "o1"
    assert [p.chunk.chunk_id for p in per_project.passed] == ["u1"]


def test_the_walk_counts_unserved_chunks_ahead_of_its_choice_and_traces_ineligible_ones() -> None:
    chunks = [_urgent("x", "urg_urgent", project=_OTHER), _urgent("a", "urg_standard")]
    walk = _walk(chunks)
    assert walk.unserved == 1
    assert walk.choice is not None and walk.choice.chunk.chunk_id == "a"
    ineligible = walk_matched_entries(
        chunks[1:],
        served={_PROJECT},
        graphs={"gr_1": _graph([_BUILD])},
        facts={},
        capabilities=[],
        blocked={},
        policy=QueueMatchPolicy.PASS_OVER,
    )
    assert ineligible.choice is None
    assert [p.reason for p in ineligible.passed] == [PassedReason.INELIGIBLE]


def test_the_choice_of_the_walk_is_what_select_matched_entry_returns() -> None:
    chunks = [_urgent("u1", "urg_urgent"), _urgent("s1", "urg_standard")]
    graphs = {"gr_1": _graph([_BUILD])}
    facts = {c.chunk_id: ChunkFacts(minted=True, promoted=True) for c in chunks}
    capabilities = [_capability("claude", default=True)]
    blocked = {"u1": ["p"]}
    policy = QueueMatchPolicy.PASS_OVER
    selected = select_matched_entry(
        chunks, served={_PROJECT}, graphs=graphs, facts=facts, capabilities=capabilities, blocked=blocked, policy=policy
    )
    walked = walk_matched_entries(
        chunks, served={_PROJECT}, graphs=graphs, facts=facts, capabilities=capabilities, blocked=blocked, policy=policy
    )
    assert selected == walked.choice
