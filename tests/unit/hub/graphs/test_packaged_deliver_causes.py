"""Every delivery cause reaches the agent a packaged graph's ``deliver`` hands a failed attempt to (unit tier).

Each section of ``delivery-findings`` names one :class:`DeliveryCause`; the worker ``deliver``'s ``conflict`` or
``failure`` edge sends the chunk to reads that slug and must find what to do about it in the prompt it is given — the
destination node's prompt with the edge's ``prompt_addendum``."""

from __future__ import annotations

import re

import pytest

from blizzard.hub.delivery.actions.landing.findings import DeliveryCause
from blizzard.hub.domain.graph.model import GraphDoc
from blizzard.hub.graphs import PACKAGED

_GRAPHS = ("advanced-development-workflow", "basic-development-workflow", "basic-harness-workflow")
_EDGES = ("conflict", "failure")


def _doc(name: str) -> GraphDoc:
    return PACKAGED.named(name).doc


def _delivered(doc: GraphDoc, choice: str) -> str:
    """The prompt surface ``deliver``'s ``choice`` edge delivers: its destination's prompt and the edge's addendum."""
    (deliver,) = (node for node in doc.nodes if node.name == "deliver")
    assert deliver.judgement is not None
    (edge,) = (c for c in deliver.judgement.choices if c.name == choice)
    (destination,) = (node for node in doc.nodes if node.name == edge.to)
    return "\n".join([destination.prompt or "", edge.prompt_addendum or ""])


@pytest.mark.parametrize("choice", _EDGES)
@pytest.mark.parametrize("graph", _GRAPHS)
def test_every_delivery_cause_is_in_the_prompt_a_deliver_edge_delivers(graph: str, choice: str) -> None:
    surface = _delivered(_doc(graph), choice)

    missing = [str(cause) for cause in DeliveryCause if f"`{cause}`" not in surface]

    assert missing == [], f"{graph}: `deliver`'s `{choice}` edge delivers no action for {missing}"


@pytest.mark.parametrize("graph", _GRAPHS)
def test_history_repairs_and_safe_rewrite_reach_delivery_bounce(graph: str) -> None:
    surface = _delivered(_doc(graph), "conflict")
    for instruction in (
        "`non-linear`",
        "`multi-commit`",
        "`linear`",
        "`single-commit`",
        "conventional",
        "newest",
        "expected",
        "force-with-lease=refs/heads/<branch>:<expected-remote-sha>",
        "already-landed",
        "no-op rebase",
    ):
        assert instruction in surface, (graph, instruction)


@pytest.mark.parametrize("graph", _GRAPHS)
def test_conflict_description_names_history_causes(graph: str) -> None:
    (deliver,) = (node for node in _doc(graph).nodes if node.name == "deliver")
    assert deliver.judgement is not None
    (edge,) = (choice for choice in deliver.judgement.choices if choice.name == "conflict")
    assert edge.description is not None
    assert "non-linear" in edge.description
    assert "multi-commit" in edge.description


@pytest.mark.parametrize("graph", _GRAPHS)
def test_unknown_history_requires_help_before_rewrite(graph: str) -> None:
    doc = _doc(graph)
    (pre_release,) = (node for node in doc.nodes if node.name == "pre-release")
    prompts = [pre_release.prompt or "", _delivered(doc, "conflict")]
    for prompt in prompts:
        assert "unrecognized" in prompt
        assert "stop and ask" in prompt
        assert "old-peer" in prompt


@pytest.mark.parametrize("choice", _EDGES)
def test_resolve_guards_apply_to_every_rewrite_including_signing(choice: str) -> None:
    surface = " ".join(_delivered(_doc("advanced-development-workflow"), choice).split())
    # The common guard must precede the numbered cases, not live only in case 1:
    # signing also rewrites history and must not bypass these checks.
    guard = surface.split("1. **", 1)[0].lower()
    assert "rewrit" in guard
    assert "newest" in guard and "git_commit" in guard
    assert "ownership" in guard or "owned" in guard
    assert "expected" in guard and ("tip" in guard or "sha" in guard)
    assert "fetched" in guard or "remote" in guard
    assert "already-landed" in guard and ("skip" in guard or "exclud" in guard)
    assert re.search(r"(?:check|verif).{0,160}(?:shape|history)", guard)
    assert re.search(r"(?:fresh|fetch).{0,80}(?:effective )?base", guard)
    signature = surface.split("`branch-rule/signatures`:", 1)[1].split("- `branch-rule/review`", 1)[0]
    assert "sign" in signature.lower()


@pytest.mark.parametrize("graph", _GRAPHS)
def test_rewrite_and_declaration_safety_in_delivery_prompts(graph: str) -> None:
    doc = _doc(graph)
    (pre_release,) = (node for node in doc.nodes if node.name == "pre-release")
    prompts = [pre_release.prompt or ""]
    if graph == "advanced-development-workflow":
        prompts.append(_delivered(doc, "conflict"))

    for prompt in prompts:
        text = " ".join(prompt.lower().split())
        # Explicit timing matters: a warning after consolidation is not enough.
        assert re.search(
            r"before .{0,100}(?:rewrit|consolidat).{0,250}(?:history|policy)"
            r"|(?:history|policy).{0,250}before .{0,100}(?:rewrit|consolidat)",
            text,
        ), graph
        assert re.search(r"before .{0,100}declar.{0,250}(?:ownership|owned)", text), graph
        assert re.search(r"before .{0,100}declar.{0,250}(?:expected|remote tip)", text), graph
        assert re.search(
            r"(?:verified|declared).{0,80}(?:prior|previous).{0,50}(?:sha|tip)"
            r"|(?:prior|previous).{0,50}(?:sha|tip).{0,80}(?:verified|declared)",
            text,
        ), graph
        assert re.search(r"(?:empty|no.code|no changes).{0,160}base|base.{0,160}(?:empty|no.code|no changes)", text), (
            graph
        )
        assert re.search(r"(?:empty|no.code|no changes).{0,160}(?:re.declar|declar)", text), graph
        assert re.search(r"(?:no|never|without|do not).{0,50}(?:empty|fabricat).{0,40}commit", text), graph


@pytest.mark.parametrize("graph", _GRAPHS)
def test_publication_safety_after_rollup_and_empty_delta(graph: str) -> None:
    doc = _doc(graph)
    (pre_release,) = (node for node in doc.nodes if node.name == "pre-release")
    pre = " ".join((pre_release.prompt or "").lower().split())
    prompts = [pre]
    if graph == "advanced-development-workflow":
        prompts.append(" ".join(_delivered(doc, "conflict").lower().split()))

    # Reattachment, not only publication, needs affirmative proof of both facts.
    assert re.search(r"before .{0,100}(?:reattach|reconnect).{0,250}(?:verif|confirm)", pre), graph
    assert re.search(r"(?:verif|confirm).{0,150}ownership", pre), graph
    assert re.search(r"(?:verif|confirm).{0,150}(?:expected|remote tip)", pre), graph
    assert re.search(r"(?:only|one).{0,100}(?:surviv|pointer|branch).{0,100}(?:repo|declar)", pre), graph

    for text in prompts:
        # The empty path must distinguish a remote already at base from one still needing publication.
        assert re.search(r"(?:remote|branch).{0,100}base.contain|base.contain.{0,100}(?:remote|branch)", text), graph
        assert re.search(r"(?:otherwise|if not|if .{0,60}not).{0,160}(?:push|lease)", text), graph
        assert re.search(r"(?:push|lease).{0,200}(?:verif|confirm).{0,100}(?:remote|tip)", text), graph
        # Shape is checked against the current fetched base before publishing, including signature repairs.
        assert re.search(r"(?:check|verif).{0,160}(?:shape|history)", text), graph
        assert re.search(r"(?:fresh|fetch).{0,80}(?:effective )?base", text), graph
        assert re.search(
            r"(?:check|verif).{0,200}before .{0,80}(?:push|publish|publication|declar)"
            r"|before .{0,80}(?:push|publish|publication|declar).{0,100}(?:check|verif)",
            text,
        ), graph


@pytest.mark.parametrize("graph", _GRAPHS)
def test_pre_release_already_pushed_and_no_code_still_require_lane_checks(graph: str) -> None:
    (node,) = (node for node in _doc(graph).nodes if node.name == "pre-release")
    text = " ".join((node.prompt or "").lower().split())
    assert re.search(
        r"(?:rebase|update).{0,120}(?:fresh|fetch).{0,100}base.{0,100}(?:contain|ancestor)"
        r"|(?:fresh|fetch).{0,100}base.{0,150}(?:contain|ancestor).{0,150}(?:already.pushed|already .{0,30}pushed)",
        text,
    ), graph
    assert text.find("## publish") > text.find("## consolidate") >= 0, graph
    assert text.find("no-code", text.find("## publish")) > 0, graph
    assert re.search(r"(?:check|verif|lint|test)", text[text.find("## consolidate") : text.find("## publish")]), graph
    assert re.search(
        r"(?:before|after).{0,100}(?:no.code|empty).{0,180}(?:check|verif|lint|test)"
        r"|(?:check|verif|lint|test).{0,180}before.{0,100}(?:push|publish|declar)",
        text,
    ), graph


def test_resolve_held_route_does_not_rewrite() -> None:
    surface = _delivered(_doc("advanced-development-workflow"), "conflict").lower()
    held = surface.split("`held`:", 1)[1].split("\n-", 1)[0]
    assert re.search(r"leave .{0,30}alone|(?:no|not|never|without).{0,50}rewrit", held)


def test_resolve_judgement_accepts_verified_no_code_without_ignoring_other_red_checks() -> None:
    (resolve,) = (node for node in _doc("advanced-development-workflow").nodes if node.name == "resolve")
    assert resolve.judgement is not None
    text = " ".join((resolve.judgement.prompt or "").lower().split())
    assert re.search(r"(?:verified|verify).{0,150}(?:no.code|base.contain)|(?:no.code|base.contain).{0,150}verif", text)
    assert re.search(r"(?:other|remaining).{0,100}(?:red|check)|(?:red|check).{0,100}(?:other|remaining)", text)
    assert "`resolved`" in text and "red" in text
