"""What a report's statement of a mark does to the one held (unit tier)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import pytest

from winter_fleet.foundation.marks import Mark
from winter_fleet.hub.domain.kernel.mark_icons import IReadMarkIcons
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.runners.marks import JudgedMark, MarkStatement, ReportedMarks

_HELD, _NOT_HELD = "a" * 64, "b" * 64
_FIRE = Mark(emoji="🔥")


@dataclass
class _Icons:
    asked: list[str] = field(default_factory=list[str])

    def holds(self, digest: str) -> bool:
        self.asked.append(digest)
        return digest == _HELD


def _judge(statement: MarkStatement | None, held: Mark | None = _FIRE) -> JudgedMark:
    return ReportedMarks(icons=cast(IReadMarkIcons, _Icons())).judge(statement, held=held, owner_id="rn_a")


def test_a_mark_the_tenant_can_show_replaces_the_held_one_and_a_stated_none_clears_it() -> None:
    assert _judge(MarkStatement(emoji="🚀")) == JudgedMark(Mark(emoji="🚀"))
    assert _judge(MarkStatement(icon_digest=_HELD)) == JudgedMark(Mark(icon_digest=_HELD))
    assert _judge(MarkStatement()) == JudgedMark(None)


def test_an_icon_the_tenant_does_not_hold_keeps_the_mark_and_is_asked_for() -> None:
    assert _judge(MarkStatement(icon_digest=_NOT_HELD)) == JudgedMark(UNSET, icon_wanted=_NOT_HELD)


@pytest.mark.parametrize(
    "statement",
    [
        None,
        MarkStatement(readable=False),
        MarkStatement(emoji="ok"),
        MarkStatement(emoji="\ud83d"),
        MarkStatement(icon_digest="not-a-digest"),
        MarkStatement(emoji="🔥", icon_digest=_HELD),
    ],
)
def test_nothing_stated_or_nothing_usable_keeps_the_mark(statement: MarkStatement | None) -> None:
    assert _judge(statement) == JudgedMark(UNSET)


def test_restating_the_held_icon_reads_no_icon() -> None:
    icons = _Icons()
    held = Mark(icon_digest=_HELD)
    judged = ReportedMarks(icons=cast(IReadMarkIcons, icons)).judge(
        MarkStatement(icon_digest=_HELD), held=held, owner_id="rn_a"
    )
    assert (judged, icons.asked) == (JudgedMark(held), [])
