"""A release's notes as Markdown — pure over the notes, the also-in map, and the commit block's text."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from winter_fleet.tools.change_notes.breaks import NamedBreak
from winter_fleet.tools.change_notes.contract import UPGRADE_HEADING, Kind, Note, headings

UPGRADE_DOC_URL = "https://github.com/c5xlabs/winter-fleet/blob/{tag}/docs/upgrade.md#{anchor}"
NOTES_DIR_URL = "https://github.com/c5xlabs/winter-fleet/tree/{tag}/changes/{version}"
COMMITS_URL = "https://github.com/c5xlabs/winter-fleet/commits/{tag}"
# GitHub refuses a release body over 125,000 characters; the budget keeps room under that.
BODY_BUDGET = 120_000
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")
_KIND_SECTIONS = ((Kind.ADDED, "Added"), (Kind.CHANGED, "Changed"), (Kind.FIXED, "Fixed"), (Kind.SECURITY, "Security"))
# The note lists a body still over budget without its commits gives up in turn, each to a pointer at the notes.
_COLLAPSIBLE = ("Fixed", "Changed", "Added")


class BodyTooLong(ValueError):
    """The notes do not fit the budget even with every collapsible section collapsed."""


def split(note: Note) -> tuple[str, str]:
    """The body before its ``## Upgrade`` section, and that section's text (empty when there is none)."""
    lines = note.body.splitlines()
    start = next((i for lvl, text, i in headings(note.body) if (lvl, text) == (2, UPGRADE_HEADING)), None)
    if start is None:
        return note.body.strip(), ""
    return "\n".join(lines[:start]).strip(), "\n".join(lines[start + 1 :]).strip()


def _item(text: str, marker: str, trailer: str = "") -> str:
    lines = text.splitlines()
    if marker:
        lines[-1] += f" {marker}"
    lines.extend([trailer] if trailer else [])
    return "\n".join(("- " if i == 0 else "  ") + line if line else "" for i, line in enumerate(lines))


def _section(title: str, parts: Sequence[str], *, separator: str = "\n") -> str:
    return f"## {title}\n\n" + separator.join(parts) + "\n" if parts else ""


def _section_of(note: Note) -> str:
    kind = note.fields["kind"]
    if note.fields.get("breaking") is True:
        return "Breaking changes"
    if kind == Kind.DEPRECATED:
        return "Deprecated"
    if kind == Kind.REMOVED:
        return "Changed"
    return next(title for k, title in _KIND_SECTIONS if k == kind)


def _upgrade_entry(note: Note, tag: str, prose: str, upgrade: str) -> str:
    return f"### {_title(note, tag, prose)}\n\n{upgrade}"


def first_sentence(prose: str) -> str:
    """The first sentence of prose, with whitespace normalized to one line."""
    return _SENTENCE_END.split(" ".join(prose.split()), maxsplit=1)[0]


def _title(note: Note, tag: str, prose: str) -> str:
    sentence = first_sentence(prose)
    guide = note.fields.get("upgrade-guide")
    return f"[{sentence}]({UPGRADE_DOC_URL.format(tag=tag, anchor=guide)})" if isinstance(guide, str) else sentence


def _collapsed(title: str, count: int, tag: str) -> str:
    version = tag.removeprefix("v").split("-", 1)[0]
    entries = "entry" if count == 1 else "entries"
    url = NOTES_DIR_URL.format(tag=tag, version=version)
    return f"{count} {entries}, too many for this page: each is a note in [`changes/{version}/`]({url})."


def _commits(commits: str) -> str:
    return f"## Commits\n\n<details>\n<summary>Commits</summary>\n\n{commits.strip()}\n\n</details>\n"


def _commits_pointer(commits: str, tag: str) -> str:
    count = sum(line.startswith("- ") for line in commits.splitlines())
    entries = "commit" if count == 1 else "commits"
    url = COMMITS_URL.format(tag=tag)
    return f"## Commits\n\n{count} {entries}, too many for this page: see [the history at `{tag}`]({url}).\n"


def render(
    tag: str,
    notes: Sequence[Note],
    also_in: Mapping[str, Sequence[str]],
    commits: str,
    turned_on: Sequence[str] = (),
    schedule: Mapping[str, str] | None = None,
    breaks: Sequence[NamedBreak] = (),
    budget: int = BODY_BUDGET,
) -> str:
    """The published notes for ``tag``: sections in order, empty ones omitted, then the collapsed commits.

    Over ``budget`` characters, the commits give way to a count and a link to the tag's history, when that is shorter;
    then each of :data:`_COLLAPSIBLE` in turn gives its list up for a count and a link to the release's notes until the
    text fits; :class:`BodyTooLong` when it does not fit even then."""
    grouped: dict[str, list[str]] = {}
    upgrades: list[str] = []
    by_note: dict[str, list[str]] = {}
    for named in breaks:
        entry = named.entry
        by_note.setdefault(named.note.id, []).append(f"- {entry.where} ({entry.surface}) in {entry.release}")
    for note in sorted(notes, key=lambda n: n.id):
        prose, upgrade = split(note)
        versions = also_in.get(note.id, ())
        marker = f"(also in {', '.join(versions)})" if versions else ""
        line = (schedule or {}).get(note.id, note.fields.get("removes-in"))
        trailer = f"Removal planned for {line}." if note.fields["kind"] == Kind.DEPRECATED else ""
        grouped.setdefault(_section_of(note), []).append(_item(prose, marker, trailer))
        recorded = by_note.get(note.id, [])
        if upgrade or recorded:
            details = "\n\n".join(
                part for part in (upgrade, "Recorded breaks:\n" + "\n".join(recorded) if recorded else "") if part
            )
            upgrades.append(_upgrade_entry(note, tag, prose, details))
    order = ("Breaking changes", "Deprecated", *(title for _, title in _KIND_SECTIONS))

    commit_section = _commits(commits)

    def compose(collapsed: Sequence[str]) -> str:
        sections = [
            _section("Upgrade notes", upgrades, separator="\n\n"),
            _section("Turned on", [f"- {summary}" for summary in turned_on]),
            *(
                _section(title, [_collapsed(title, len(grouped[title]), tag)])
                if title in collapsed
                else _section(title, grouped.get(title, []))
                for title in order
            ),
            commit_section,
        ]
        return "\n".join(s for s in sections if s)

    collapsed: list[str] = []
    text = compose(collapsed)
    pointer = _commits_pointer(commits, tag)
    if len(text) > budget and len(pointer) < len(commit_section):
        commit_section = pointer
        text = compose(collapsed)
    for title in _COLLAPSIBLE:
        if len(text) <= budget:
            break
        if grouped.get(title):
            collapsed.append(title)
            text = compose(collapsed)
    if len(text) > budget:
        raise BodyTooLong(f"the release notes run to {len(text)} characters, over the {budget} a release body holds")
    return text
