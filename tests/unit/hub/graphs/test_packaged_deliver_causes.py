"""Every delivery cause reaches the agent a packaged graph's ``deliver`` hands a failed attempt to (unit tier).

Each section of ``delivery-findings`` names one :class:`DeliveryCause`; the worker ``deliver``'s ``conflict`` or
``failure`` edge sends the chunk to reads that slug and must find what to do about it in the prompt it is given — the
destination node's prompt with the edge's ``prompt_addendum``."""

from __future__ import annotations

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
