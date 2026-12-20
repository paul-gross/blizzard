"""blizzard:unit-test for the breaks cross-check: which recorded breaks a version's notes name."""

from __future__ import annotations

from typing import TypedDict, Unpack

import pytest

from winter_fleet.tools.change_notes.breaks import BreakEntry, cross_check
from winter_fleet.tools.change_notes.contract import Note


class _NoteFields(TypedDict, total=False):
    breaking: bool
    surfaces: list[str]
    breaks: list[str]


def _note(note_id: str, **fields: Unpack[_NoteFields]) -> Note:
    return Note(path=f"changes/0.3.0/{note_id}.md", directory="0.3.0", id=note_id, fields=fields, body="Body.\n")


_ROUTE = BreakEntry("v0.2.0", "http-api", "GET /old")


def test_a_breaking_note_naming_the_surface_and_where_names_the_entry() -> None:
    note = _note("a", breaking=True, surfaces=["http-api"], breaks=["GET /old", "GET /ghost"])
    check = cross_check([_ROUTE], [note])
    assert [(n.entry, n.note.id) for n in check.named] == [(_ROUTE, "a")]
    assert check.unnamed == () and check.unrecorded == (("http-api", "GET /ghost"),)


def test_multi_surface_declarations_warn_only_for_names_not_recorded_on_any_declared_surface() -> None:
    note = _note("a", breaking=True, surfaces=["http-api", "wire"], breaks=["GET /old", "GET /ghost"])
    check = cross_check([_ROUTE, BreakEntry("v0.2.0", "other", "GET /ghost")], [note])
    assert len(check.named) == 1
    assert check.unnamed == (BreakEntry("v0.2.0", "other", "GET /ghost"),)
    assert check.unrecorded == (("http-api", "GET /ghost"), ("wire", "GET /ghost"))


@pytest.mark.parametrize(
    "fields",
    [
        {"breaking": False, "surfaces": ["http-api"], "breaks": ["GET /old"]},
        {"breaking": True, "surfaces": ["cli"], "breaks": ["GET /old"]},
        {"breaking": True, "surfaces": ["http-api"], "breaks": ["GET /other"]},
    ],
)
def test_a_non_breaking_note_a_wrong_surface_or_a_wrong_name_leaves_the_entry_unnamed(fields: _NoteFields) -> None:
    check = cross_check([_ROUTE], [_note("a", **fields)])
    assert check.named == () and check.unnamed == (_ROUTE,)


def test_an_entry_only_an_inherited_note_names_is_neither_named_nor_unnamed() -> None:
    shipped = _note("shipped", breaking=True, surfaces=["http-api"], breaks=["GET /old", "GET /gone"])
    check = cross_check([_ROUTE], [_note("fix")], [shipped])
    assert check.named == () and check.unnamed == () and check.unrecorded == ()


def test_a_note_of_the_release_itself_names_an_entry_an_inherited_note_also_names() -> None:
    own = _note("own", breaking=True, surfaces=["http-api"], breaks=["GET /old"])
    shipped = _note("shipped", breaking=True, surfaces=["http-api"], breaks=["GET /old"])
    check = cross_check([_ROUTE], [own], [shipped])
    assert [(n.entry, n.note.id) for n in check.named] == [(_ROUTE, "own")]
