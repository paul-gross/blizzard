"""The breaks cross-check: which of ``winter-fleet-compat``'s recorded breaks a release's notes name."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.roles import domain_model
from winter_fleet.tools.change_notes.contract import Note
from winter_fleet.tools.compat.reader import BREAKS_FILE, tag_breaks


class BreaksFileInvalid(RuntimeError):
    """``compat-breaks.json`` is missing, unreadable, or not the document ``winter-fleet-compat`` writes."""


@domain_model
@dataclass(frozen=True)
class BreakEntry:
    """One break ``winter-fleet-compat`` lets through: the release it breaks, its surface, and where."""

    release: str
    surface: str
    where: str

    def __str__(self) -> str:
        return f"{self.surface} {self.where} (breaks {self.release})"


@domain_model
@dataclass(frozen=True)
class NamedBreak:
    """A recorded break and the note that names it."""

    entry: BreakEntry
    note: Note


@domain_model
@dataclass(frozen=True)
class BreaksCheck:
    """A cross-check's outcome: breaks named, breaks no note names, and declared pairs no break records."""

    named: tuple[NamedBreak, ...]
    unnamed: tuple[BreakEntry, ...]
    unrecorded: tuple[tuple[str, str], ...]


def declared_pairs(note: Note) -> set[tuple[str, str]]:
    """The ``(surface, where)`` a breaking note declares: each of its surfaces against each name in ``breaks``."""
    if note.fields.get("breaking") is not True:
        return set()
    surfaces: Iterable[object] = note.fields.get("surfaces") or []
    names: Iterable[object] = note.fields.get("breaks") or []
    return {(str(surface), str(name).strip()) for surface in surfaces for name in names}


def parse_breaks(text: str) -> tuple[str, tuple[BreakEntry, ...]]:
    """The tag a ``compat-breaks.json`` judged and its entries, one per element."""
    try:
        document = json.loads(text)
        return document["tag"], tuple(
            BreakEntry(item["release"], item["surface"], item["where"]) for item in document["breaks"]
        )
    except (ValueError, KeyError, TypeError) as error:
        raise BreaksFileInvalid(f"{BREAKS_FILE} is unreadable: {error!r}") from error


def read_breaks(path: Path) -> tuple[str, tuple[BreakEntry, ...]]:
    """``parse_breaks`` over the file at ``path``."""
    try:
        return parse_breaks(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise BreaksFileInvalid(f"{path} could not be read: {error}") from error


def compat_breaks(root: Path, version: str) -> tuple[BreakEntry, ...]:
    """The breaks ``winter-fleet-compat --tag <version>`` lets through at ``root``."""
    return parse_breaks(tag_breaks(root, version))[1]


def cross_check(entries: Sequence[BreakEntry], notes: Sequence[Note], inherited: Sequence[Note] = ()) -> BreaksCheck:
    """Match each entry to the note, by id, whose declared (surface, where) is the entry's.

    An entry no note names but an ``inherited`` note does — one an earlier release on a patch's line shipped — is
    neither named again nor unnamed: the line already published it."""
    ordered = sorted(notes, key=lambda n: n.id)
    declared = {note.id: declared_pairs(note) for note in ordered}
    shipped = {pair for note in inherited for pair in declared_pairs(note)}
    named: list[NamedBreak] = []
    unnamed: list[BreakEntry] = []
    for entry in entries:
        owner = next((n for n in ordered if (entry.surface, entry.where) in declared[n.id]), None)
        if owner is not None:
            named.append(NamedBreak(entry, owner))
        elif (entry.surface, entry.where) not in shipped:
            unnamed.append(entry)
    recorded = {(e.surface, e.where) for e in entries}
    unrecorded_pairs: set[tuple[str, str]] = set()
    for pairs in declared.values():
        recorded_names = {where for _, where in pairs & recorded}
        unrecorded_pairs.update(pair for pair in pairs if pair[1] not in recorded_names)
    unrecorded = sorted(unrecorded_pairs)
    return BreaksCheck(tuple(named), tuple(unnamed), tuple(unrecorded))


def unnamed_lines(check: BreaksCheck, hint: str = "") -> str:
    """The refusal text for a check's unnamed entries: one line each, then the count; ``hint`` ends each line."""
    return "\n".join(
        [
            *(f"no breaking note names {entry}{hint}" for entry in check.unnamed),
            f"{len(check.unnamed)} compat break(s) unnamed",
        ]
    )
