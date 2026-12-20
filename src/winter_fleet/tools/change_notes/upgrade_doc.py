"""``docs/upgrade.md`` boundaries moved between release headings — pure over the document's text."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model
from winter_fleet.tools.change_notes.anchors import anchored_headings

STAGING_HEADING = "Upgrading to the next release"
RELEASE_PREFIX = "Upgrading to "


class UpgradeDocError(ValueError):
    """The document cannot take the move."""


@domain_model
@dataclass(frozen=True)
class Moved:
    """The rewritten document and the anchors of the boundaries that moved, in staging order."""

    text: str
    anchors: tuple[str, ...]


def _section_end(heads: list[tuple[str, int, int]], position: int, total: int) -> int:
    level = heads[position][1]
    return next((index for _, lvl, index in heads[position + 1 :] if lvl <= level), total)


def _trimmed(lines: list[str]) -> list[str]:
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    return lines[:end]


def _release_heading(version: str) -> str:
    return f"{RELEASE_PREFIX}{version}"


def shape_faults(text: str) -> list[str]:
    """What keeps the staging heading from being the one place, above every release, that boundaries gather in."""
    lines = text.splitlines()
    heads = anchored_headings(text)
    titles = [_title(lines[idx]) for _, lvl, idx in heads if lvl == 2]
    staging = [i for i, title in enumerate(titles) if title == STAGING_HEADING]
    faults: list[str] = []
    if len(staging) > 1:
        faults.append(f"'## {STAGING_HEADING}' appears {len(staging)} times; there is one")
    if staging:
        newest = next((i for i, t in enumerate(titles) if t.startswith(RELEASE_PREFIX) and t != STAGING_HEADING), None)
        if newest is not None and newest < staging[-1]:
            faults.append(f"'## {STAGING_HEADING}' sits below '## {titles[newest]}'; it precedes every release")
    return faults


def staged_anchors(text: str) -> set[str]:
    """Anchors under the next-release heading, including nested boundaries."""
    lines = text.splitlines()
    heads = anchored_headings(text)
    staged = next(
        (i for i, (_, lvl, idx) in enumerate(heads) if lvl == 2 and _title(lines[idx]) == STAGING_HEADING), None
    )
    if staged is None:
        return set()
    end = _section_end(heads, staged, len(lines))
    return {anchor for anchor, _, idx in heads[staged + 1 :] if idx < end}


def move_boundaries(text: str, version: str, wanted: Collection[str]) -> Moved:
    """Move each staged boundary whose anchor is in ``wanted`` under ``## Upgrading to <version>``.

    A boundary is a section under the staging heading. It lands at the end of an existing release section, or in
    a new one directly beneath the staging section, so the staging heading stays above every release. Without a
    staging heading, or with nothing wanted staged, the text is returned as it came; a document whose
    :func:`shape_faults` finds any is refused."""
    if faults := shape_faults(text):
        raise UpgradeDocError(f"docs/upgrade.md: {'; '.join(faults)}")
    lines = text.splitlines()
    heads = heads_before = anchored_headings(text)
    staged = next(
        (i for i, (_, lvl, idx) in enumerate(heads) if lvl == 2 and _title(lines[idx]) == STAGING_HEADING), None
    )
    if staged is None:
        return Moved(text, ())
    stage_end = _section_end(heads, staged, len(lines))
    ranges: list[tuple[str, int, int]] = []
    for position in range(staged + 1, len(heads)):
        anchor, _, start = heads[position]
        if start >= stage_end:
            break
        if anchor in wanted and not (ranges and start < ranges[-1][2]):
            ranges.append((anchor, start, _section_end(heads, position, len(lines))))
    if not ranges:
        return Moved(text, ())
    blocks = [_trimmed(lines[start:end]) for _, start, end in ranges]
    kept = [line for index, line in enumerate(lines) if not any(s <= index < e for _, s, e in ranges)]
    remaining = "\n".join(kept)
    heads = anchored_headings(remaining)
    target = next(
        (i for i, (_, lvl, idx) in enumerate(heads) if lvl == 2 and _title(kept[idx]) == _release_heading(version)),
        None,
    )
    if target is not None:
        end = _section_end(heads, target, len(kept))
        at = len(_trimmed(kept[:end]))
        insert = [line for block in blocks for line in ["", *block]]
    else:
        stage = next(i for i, (_, lvl, idx) in enumerate(heads) if lvl == 2 and _title(kept[idx]) == STAGING_HEADING)
        at = len(_trimmed(kept[: _section_end(heads, stage, len(kept))]))
        insert = ["", f"## {_release_heading(version)}", *[line for block in blocks for line in ["", *block]]]
    rewritten = [*kept[:at], *insert, *kept[at:]]
    trailing = "\n" if text.endswith("\n") else ""
    nested = tuple(a for a, _, i in heads_before if a in wanted and any(s <= i < e for _, s, e in ranges))
    return Moved("\n".join(rewritten) + trailing, nested)


def _title(line: str) -> str:
    return line.strip().lstrip("#").strip()
