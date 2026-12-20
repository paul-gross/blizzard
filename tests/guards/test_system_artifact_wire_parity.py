"""Docs-as-contract guard — every published garden system
artifact carries a machine-checkable pin to the wire models it documents: a `### ModelName`
heading immediately followed by a fenced ```json block whose keys are exactly that model's
field aliases, and which parses into the model without error. Renaming, adding, or removing a
field on any pinned model breaks this test until the document is updated to match."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast, get_args

import pytest
from pydantic import BaseModel

from winter_fleet.hub.system_artifacts import PACKAGED
from winter_fleet.wire import finding, garden_proposal


def _union_members(annotated: object) -> dict[str, type[BaseModel]]:
    """A discriminated union's current member types, introspected off the union alias
    itself (e.g. ``Annotated[AddFindingOp | ObservedFindingOp | GoneFindingOp,
    Field(discriminator="op")]``) rather than named by hand — so a member added to the
    union later is pinned here automatically, and
    ``test_every_pinned_model_is_covered_by_some_document`` catches it going undocumented
    rather than silently passing."""
    (union,) = get_args(annotated)[:1]
    return {member.__name__: member for member in get_args(union)}


# The documented models, by heading name. A discriminated union alias (`finding.FindingOp`,
# `finding.ReviewFindingEntry`) is not itself a model, so it's absent here — a document
# pins its member types individually instead.
_MODELS: dict[str, type[BaseModel]] = {
    "FindingCandidate": finding.FindingCandidate,
    "FindingDelta": finding.FindingDelta,
    **_union_members(finding.FindingOp),
    "GardenProposalCandidate": garden_proposal.GardenProposalCandidate,
    **_union_members(finding.ReviewFindingEntry),
    "ReviewFindingDelta": finding.ReviewFindingDelta,
    **_union_members(finding.ReviewFindingsDelivered),
}

# `### ModelName`, then a fenced ```json block — or a longer fence, which an example whose
# own strings carry ``` needs. Non-greedy body so consecutive pairs in one document are
# extracted independently rather than one match swallowing the rest.
_HEADING_AND_BLOCK = re.compile(
    r"^### (?P<name>\w+)\n+(?P<fence>`{3,})json\n(?P<body>.*?)\n(?P=fence)$", re.MULTILINE | re.DOTALL
)


def _all_documents() -> list[Path]:
    docs = PACKAGED.paths
    assert docs, f"no packaged system-artifact documents found under {PACKAGED.root}"
    return docs


def _guard_pairs(path: Path) -> list[tuple[str, str]]:
    return [(m.group("name"), m.group("body")) for m in _HEADING_AND_BLOCK.finditer(path.read_text())]


def _model_field_aliases(model: type[BaseModel]) -> set[str]:
    return {field.alias or name for name, field in model.model_fields.items()}


@pytest.mark.parametrize("doc", _all_documents(), ids=lambda p: p.name)
def test_document_carries_at_least_one_guard_pair(doc: Path) -> None:
    """A document with no `### Model` / ```json pair at all would silently let this guard lapse
    for its whole file rather than failing loudly."""
    assert _guard_pairs(doc), f"{doc} carries no '### Model' + ```json guard pair"


@pytest.mark.parametrize("doc", _all_documents(), ids=lambda p: p.name)
def test_every_guard_pair_matches_its_model_exactly(doc: Path) -> None:
    for name, body in _guard_pairs(doc):
        model = _MODELS.get(name)
        assert model is not None, f"{doc}: '### {name}' names no known wire model (add it to _MODELS if new)"
        payload: object = json.loads(body)
        assert isinstance(payload, dict), f"{doc}: '### {name}' json block is not a JSON object"
        keys = set(cast("dict[str, object]", payload))
        expected = _model_field_aliases(model)
        assert keys == expected, f"{doc}: '### {name}' json block's keys {keys} != {model.__name__}'s fields {expected}"
        # Must also actually parse into the model, not merely carry the right key set.
        model.model_validate(payload)


@pytest.mark.parametrize("doc", _all_documents(), ids=lambda p: p.name)
def test_every_pinned_model_heading_is_captured_as_a_guard_pair(doc: Path) -> None:
    """A `### Model` heading naming a pinned model whose example the pattern fails to match —
    an unexpected fence, a blank line too many — would go unchecked against its model while
    every other test here stays green; this fails it loudly instead."""
    headings = re.findall(r"^### (\w+)$", doc.read_text(), re.MULTILINE)
    pinned = [name for name in headings if name in _MODELS]
    assert sorted(name for name, _ in _guard_pairs(doc)) == sorted(pinned)


def test_every_pinned_model_is_covered_by_some_document() -> None:
    """The inverse of the per-pair check — a model dropped from every document (a rename
    nobody re-headed) fails here rather than passing by simple omission."""
    covered = {name for doc in _all_documents() for name, _ in _guard_pairs(doc)}
    assert covered == set(_MODELS), f"documented models {covered} != the pinned set {set(_MODELS)}"


def test_finding_op_members_are_introspected_off_the_union_not_named_by_hand() -> None:
    """Pins the introspection mechanism itself: a member added to, removed from, or renamed
    in the ``FindingOp`` union changes what this derives with no edit to this test file —
    the opposite of a hardcoded name list, which a new member could silently bypass."""
    assert _union_members(finding.FindingOp) == {
        "AddFindingOp": finding.AddFindingOp,
        "ObservedFindingOp": finding.ObservedFindingOp,
        "GoneFindingOp": finding.GoneFindingOp,
    }


def test_review_finding_entry_members_are_introspected_off_the_union_not_named_by_hand() -> None:
    """The ``ReviewFindingEntry`` counterpart to the assertion above
    (disposition-discriminated like ``FindingOp``)."""
    assert _union_members(finding.ReviewFindingEntry) == {
        "DeferredReviewFindingEntry": finding.DeferredReviewFindingEntry,
        "FixedReviewFindingEntry": finding.FixedReviewFindingEntry,
        "RefutedReviewFindingEntry": finding.RefutedReviewFindingEntry,
    }
