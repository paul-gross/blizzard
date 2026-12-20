"""The packaged basic-harness-workflow graph (unit tier).

Proves ``bas-hwf`` loads, inlines its prompt file references, and passes mint-time
validation clean — so a fresh hub's ``POST /graphs`` of it can never be rejected.
"""

from __future__ import annotations

from tests.support.scaffolding import TEST_CATALOGUE
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.node_steps import Executor, SessionMode
from winter_fleet.hub.domain.graph.model import GraphDoc, NodeDoc
from winter_fleet.hub.domain.graph.validation import Validator
from winter_fleet.hub.graphs import PACKAGED

_GRAPH = PACKAGED.named("basic-harness-workflow")


def _doc() -> GraphDoc:
    return _GRAPH.doc


def _node(doc: GraphDoc, name: str) -> NodeDoc:
    node = doc.node(name)
    assert node is not None, name
    return node


def test_bas_hwf_validates_with_no_errors_or_warnings() -> None:
    result = Validator.of(_doc(), TEST_CATALOGUE).result
    assert result.ok, result.errors
    assert result.warnings == []


def test_bas_hwf_is_packaged() -> None:
    assert _GRAPH.path in PACKAGED.paths


def test_bas_hwf_shape_is_the_six_node_frontier_build_advanced_gate_lane() -> None:
    doc = _doc()
    assert doc.name == "bas-hwf"
    assert doc.entry == "build"
    assert [n.name for n in doc.nodes] == [
        "build",
        "review",
        "iterate",
        "pre-release",
        "deliver",
        "record-findings",
        "retrospective",
    ]
    assert doc.node("plan") is None  # no plan-gate, same as bas-dwf
    assert _node(doc, "build").executor is Executor.RUNNER
    assert _node(doc, "review").executor is Executor.RUNNER
    assert _node(doc, "iterate").executor is Executor.RUNNER
    assert _node(doc, "pre-release").executor is Executor.RUNNER
    assert _node(doc, "deliver").executor is Executor.HUB
    assert _node(doc, "record-findings").executor is Executor.HUB
    assert _node(doc, "retrospective").executor is Executor.RUNNER


def test_bas_hwf_five_pools_retier_review_iterate_and_prerelease_off_frontier() -> None:
    doc = _doc()
    assert set(doc.sessions) == {"code", "gate", "iteration", "prerelease", "retro"}
    # Frontier authors once; every gate and loop behind it runs advanced.
    assert doc.sessions["code"].model == ["blizzard:frontier"]
    assert doc.sessions["gate"].model == ["blizzard:advanced"]
    assert doc.sessions["iteration"].model == ["blizzard:advanced"]
    assert doc.sessions["prerelease"].model == ["blizzard:advanced"]
    assert doc.sessions["retro"].model == ["blizzard:basic"]
    assert doc.sessions["retro"].rotate is None
    # The build, iterate, and pre-release lineages are each bounded — every one can
    # accumulate across its own loop; the gate is only ever reached fresh, so it is not.
    assert doc.sessions["code"].rotate is not None
    assert doc.sessions["iteration"].rotate is not None
    assert doc.sessions["prerelease"].rotate is not None
    assert doc.sessions["gate"].rotate is None
    # A uniform ceiling above every bounded lineage's rotate bound, inert on gate.
    for pool in ("code", "gate", "iteration", "prerelease"):
        assert doc.sessions[pool].compaction_window == "450000"


def test_bas_hwf_node_continuity() -> None:
    doc = _doc()
    assert (_node(doc, "build").session, _node(doc, "build").session_source) == (SessionMode.RESUME, "code")
    assert (_node(doc, "review").session, _node(doc, "review").session_source) == (SessionMode.FRESH, "gate")
    assert (_node(doc, "iterate").session, _node(doc, "iterate").session_source) == (SessionMode.RESUME, "iteration")
    assert (_node(doc, "pre-release").session, _node(doc, "pre-release").session_source) == (
        SessionMode.RESUME,
        "prerelease",
    )
    retrospective = doc.node("retrospective")
    assert retrospective is not None
    # Cold on its own basic-tier pool: the prerelease lineage never saw build or iterate,
    # and the retrospective reconstructs the journey from the chunk record.
    assert (retrospective.session, retrospective.session_source) == (SessionMode.FRESH, "retro")


def test_bas_hwf_target_routing_table() -> None:
    """The full ``bas-hwf`` node-to-node routing table."""
    doc = _doc()

    def routes(name: str) -> dict[str, str | None]:
        node = doc.node(name)
        assert node is not None and node.judgement is not None
        return {c.name: c.to for c in node.judgement.choices}

    assert routes("build") == {"pass": "review", "fail": "build"}
    assert routes("review") == {"pass": "pre-release", "fail": "iterate"}
    assert routes("iterate") == {"pass": "review", "fail": "iterate"}
    assert routes("pre-release") == {"clean": "deliver", "insignificant": "review", "significant": "iterate"}
    assert routes("deliver") == {
        "landed": "record-findings",
        "conflict": "pre-release",
        "failure": "pre-release",
        "inherited-failure": "iterate",
    }
    assert routes("record-findings") == {
        "recorded": "retrospective",
        "invalid": "retrospective",
        "failure": "retrospective",
    }
    assert routes("retrospective") == {"recorded": "done"}


def test_bas_hwf_produces() -> None:
    doc = _doc()
    build_produces = {(p.name, p.kind) for p in _node(doc, "build").produces}
    assert ("commit", ArtifactKind.GIT_COMMIT) in build_produces
    assert any(p.name == "review-findings" for p in _node(doc, "review").produces)
    assert any(p.name == "review-finding-delta" for p in _node(doc, "review").produces)
    assert any(p.name == "retrospective" for p in _node(doc, "retrospective").produces)


def test_bas_hwf_pre_release_redeclares_the_commit_and_produces_retrospective() -> None:
    doc = _doc()
    pre_release_produces = {(p.name, p.kind) for p in _node(doc, "pre-release").produces}
    assert ("commit", ArtifactKind.GIT_COMMIT) in pre_release_produces
    assert any(p.name == "pre-release-summary" for p in _node(doc, "pre-release").produces)
    assert any(p.name == "retrospective" for p in _node(doc, "pre-release").produces)


def test_bas_hwf_review_finding_refutes_is_produced_only_by_iterate() -> None:
    doc = _doc()
    producing = {node.name for node in doc.nodes if any(p.name == "review-finding-refutes" for p in node.produces)}
    assert producing == {"iterate"}
    iterate_produces = {(p.name, p.kind) for p in _node(doc, "iterate").produces}
    assert ("commit", ArtifactKind.GIT_COMMIT) in iterate_produces


def test_bas_hwf_prompts_are_inlined_not_paths() -> None:
    doc = _doc()
    for node in doc.nodes:
        if node.prompt is not None:
            assert not node.prompt.startswith("./")
        if node.judgement is not None and node.judgement.prompt is not None:
            assert not node.judgement.prompt.startswith("./")
