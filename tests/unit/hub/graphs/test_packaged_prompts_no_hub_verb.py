"""No packaged node prompt names a hub verb, or the Python runner client (unit tier).

A worker holds no hub credential and no `BZ_HUB_URL` in its spawn environment — `winter
hub` is the operator's own CLI, over a different transport than the
fleet-scoped `winter runner` verbs a worker's prompt may name. Sibling to the
deprecated-`attach`-alias guard, ``tests/unit/hub/graphs/test_packaged_prompts_attach.py``."""

from __future__ import annotations

import pytest

from winter_fleet.hub.domain.graph.model import GraphDoc, NodeDoc
from winter_fleet.hub.graphs import PACKAGED


def _packaged_graphs() -> list[tuple[str, GraphDoc]]:
    """(graph directory name, loaded+inlined GraphDoc) for every packaged graph."""
    return [(f.path.parent.name, f.doc) for f in PACKAGED.files]


def _node_prompt_text(node: NodeDoc) -> str:
    """The node's full inlined prompt surface — main prompt, judgement prompt, and every
    choice's `prompt_addendum`. An addendum is a separate inlined surface from the main
    prompt (`winter_fleet.hub.graphs.__init__.Inliner`, `ChoiceDoc.prompt_addendum`) and a
    worker reads it the same as the rest on the path that routes through it."""
    parts = [node.prompt or ""]
    if node.judgement is not None:
        parts.append(node.judgement.prompt or "")
        for choice in node.judgement.choices:
            parts.append(choice.prompt_addendum or "")
    return "\n".join(parts)


def test_packaged_graphs_are_discovered() -> None:
    """Anchor: the enumeration `_packaged_graphs()` parametrizes below is non-empty, so a
    green run means the assertion actually ran — guards against the guard silently
    passing were `PACKAGED.files` ever to come back empty."""
    assert _packaged_graphs(), "no packaged graphs found — PACKAGED.files is empty"


def test_no_packaged_prompt_assumes_a_feat_branch_prefix() -> None:
    """The branch name is declared from the project's guidance, so no packaged prompt
    hard-codes a `feat/` prefix."""
    offenders = [str(p) for p in PACKAGED.root.glob("*/prompts/*.md") if "feat/" in p.read_text(encoding="utf-8")]
    assert not offenders, offenders


@pytest.mark.parametrize(
    ("graph_name", "doc"),
    [pytest.param(g, doc, id=g) for g, doc in _packaged_graphs()],
)
def test_no_packaged_prompt_names_a_hub_verb_or_the_python_runner_client(graph_name: str, doc: GraphDoc) -> None:
    """No node prompt in any packaged graph names `winter hub`, `blizzard hub` or `blizzard runner` — a prompt reverting to
    either still works where both clients are installed, so nothing else would catch the
    regression."""
    for node in doc.nodes:
        text = _node_prompt_text(node)
        named = [cli for cli in ("winter hub", "blizzard hub", "blizzard runner") if cli in text]
        assert not named, (
            f"{graph_name}: node {node.name!r}'s prompt names {named} — a worker holds no hub credential and no "
            f"BZ_HUB_URL, and may have no Python client; use the matching `winter runner` verb instead."
        )
