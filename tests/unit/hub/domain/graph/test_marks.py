"""The mark a graph definition states (unit tier): what is read, and what validation refuses."""

from __future__ import annotations

import base64

import pytest

from tests.support.scaffolding import TEST_CATALOGUE
from winter_fleet.foundation.marks import Icon, IconMediaType
from winter_fleet.hub.domain.graph.marks import AuthoredMark
from winter_fleet.hub.domain.graph.model import GraphDoc
from winter_fleet.hub.domain.graph.validation import Validator

_PNG = b"\x89PNG\r\n\x1a\n"
_ICON = {"media_type": "image/png", "data": base64.b64encode(_PNG).decode()}


def test_an_unstated_mark_is_no_mark_and_no_refusal() -> None:
    assert AuthoredMark.of(None, None) == AuthoredMark()
    assert AuthoredMark().stored() is None


def test_an_inlined_icon_is_stored_by_its_digest() -> None:
    icon = Icon(IconMediaType.PNG, _PNG)
    mark = AuthoredMark.of(None, _ICON)
    assert mark == AuthoredMark(icon=icon)
    stored = mark.stored()
    assert stored is not None
    assert (stored.emoji, stored.icon_digest) == (None, icon.digest)


@pytest.mark.parametrize(
    ("emoji", "icon", "refusal"),
    [
        ("hi", None, "`emoji` must not carry a letter"),
        ("🔥", _ICON, "`icon` a mark is an emoji or an icon, not both"),
        (None, "./mark.png", "`icon` names the file `./mark.png`, which was not inlined"),
        (None, {**_ICON, "media_type": "image/svg+xml"}, "`icon` SVG is refused"),
        (None, {**_ICON, "size": 3}, "`icon` must state a media_type and base64 data, and nothing else"),
        (None, ["x"], "`icon` must state a media_type and base64 data, and nothing else"),
    ],
)
def test_a_bad_mark_carries_its_refusal(emoji: object, icon: object, refusal: str) -> None:
    mark = AuthoredMark.of(emoji, icon)
    assert mark.refusal is not None
    assert mark.refusal.startswith(refusal)
    assert mark.stored() is None


def test_validation_names_every_refused_mark_by_its_owner() -> None:
    doc = GraphDoc.of({"name": "g", "entry": "a", "emoji": "hi", "nodes": {"a": {"emoji": 7}, "b": {"emoji": "🔥"}}})
    marks = [error for error in Validator.of(doc, TEST_CATALOGUE).errors if "`emoji`" in error]
    assert marks == ["graph: `emoji` must not carry a letter, got 'hi'", "node `a`: `emoji` must not be blank"]
