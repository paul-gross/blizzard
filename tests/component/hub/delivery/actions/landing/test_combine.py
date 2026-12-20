"""``combine`` folds a pass's repository states into one answer over stub states: a person's call, then a foreign
head, a conflict, owned failures, inherited failures, and waits, in that priority; nothing lands while any repository
is unprepared; and once every one is prepared, each lands in its project's landing order, a refusal after a landing
leaving the landed repository standing."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, cast

import pytest

from tests.support.land_action_doubles import (
    _visit,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
)
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.delivery.actions.landing.combine import combine, in_landing_order
from winter_fleet.hub.delivery.actions.landing.findings import DeliveryCause
from winter_fleet.hub.delivery.actions.landing.repo import (
    AwaitingMerge,
    Conflict,
    Failure,
    Inherited,
    Landed,
    LandingRun,
    NeedsPerson,
    NoCode,
    Ready,
    RepoLanding,
    RepoState,
    Waiting,
)
from winter_fleet.hub.domain.actions.effects import (
    ActionEscalation,
    Effect,
    EffectResult,
    EffectStatus,
    LandingRecord,
    Marker,
    Pass,
)
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.config.forges import ForgeId
from winter_fleet.hub.domain.config.repositories import ResolvedRepository
from winter_fleet.hub.forge.landing import RepositoryForge


class _Sink:
    def __init__(self) -> None:
        self.effects: list[Effect] = []

    async def record(self, effect: Effect) -> EffectResult:
        self.effects.append(effect)
        return EffectResult(EffectStatus.RECORDED)

    def landed(self) -> list[str]:
        return [e.repo for e in self.effects if isinstance(e, LandingRecord)]

    def markers(self) -> dict[str, str]:
        return {e.name: e.content for e in self.effects if isinstance(e, Marker)}


def _run() -> tuple[LandingRun, _Sink]:
    sink = _Sink()
    return LandingRun(cast(Visit, None), sink), sink


def _repo(run: LandingRun, slug: str, position: float | None = None) -> RepoLanding:
    record = ResolvedRepository(
        ForgeId("frg_1"), "acme", "main", record=f"re_{slug}", slug=slug, landing_position=position
    )
    return RepoLanding(run, f"acme/{slug}", "feat/x", "sha", record, cast(RepositoryForge, None), "forge")


def _record(slug: str, decision: str) -> dict[str, Any]:
    return {"repo": f"acme/{slug}", "number": 1, "url": "u", "decision": decision, "checks": [], "base_branch": "main"}


def _foreign(slug: str) -> Failure:
    record = {"repo": f"acme/{slug}", "number": 1, "url": "u", "decision": "foreign-head"}
    return Failure(
        ({**record, "submitted": "s", "head": "h", "offenders": ["h"]},), DeliveryCause.FOREIGN_HEAD, foreign_head=True
    )


def _ready(revision: str, landings: list[str] | None = None) -> Ready:
    async def land() -> Landed | Waiting:
        if landings is not None:
            landings.append(revision)
        return Landed(revision)

    return Ready(land)


def _refused(reason: str) -> Ready:
    async def land() -> Landed | Waiting:
        return Waiting(reason, DeliveryCause.MERGE_UNDECIDED)

    return Ready(land)


def _combine(states: Sequence[tuple[str, RepoState]]) -> tuple[Pass, _Sink, LandingRun]:
    run, sink = _run()
    stepped = [(_repo(run, slug), state) for slug, state in states]
    for repo, state in stepped:
        run.note(repo.repo, state)  # as the pass that stepped them does
    return asyncio.run(combine(run, stepped)), sink, run


def _fold(states: Sequence[tuple[str, RepoState]]) -> tuple[Pass, _Sink]:
    answer, sink, _ = _combine(states)
    return answer, sink


_ESCALATION = ActionEscalation(EscalationCause.FORGE_AUTH, "acme/a: rejected")

# One repository per verdict, from the strongest down; each answer outranks every one after it.
_PRIORITY: list[tuple[RepoState, str | None]] = [
    (NeedsPerson(_ESCALATION), None),
    (_foreign("b"), "failure"),
    (Conflict("dirty", DeliveryCause.MERGE_CONFLICT), "conflict"),
    (Failure((_record("d", "failed"),), DeliveryCause.CHECK_FAILED), "failure"),
    (Inherited((_record("e", "inherited-failure"),)), "inherited-failure"),
    (Waiting("running", DeliveryCause.CHECKS_PENDING), "pending"),
]


@pytest.mark.parametrize("strongest", range(len(_PRIORITY)))
def test_the_strongest_verdict_present_answers_the_pass_and_nothing_lands(strongest: int) -> None:
    present = _PRIORITY[strongest:]
    states = [(f"r{index}", state) for index, (state, _) in enumerate(present)] + [("z", _ready("rz"))]

    answer, sink = _fold(states)

    expected = present[0][1]
    assert answer.choice == expected
    assert (answer.escalation is not None) == (expected is None)
    assert sink.landed() == []


def test_a_foreign_head_writes_its_own_marker_and_outranks_a_conflict_elsewhere() -> None:
    answer, sink = _fold([("a", Conflict("dirty", DeliveryCause.MERGE_CONFLICT)), ("b", _foreign("b"))])

    assert answer.choice == "failure"
    assert set(sink.markers()) == {"delivery-findings/foreign-head"}


def test_the_records_that_decided_the_answer_are_handed_on_first_and_none_is_written_here() -> None:
    judged = _record("a", "wait")
    answer, sink, run = _combine(
        [
            ("a", Waiting("checks", DeliveryCause.CHECKS_PENDING, judged)),
            ("b", Failure((_record("b", "failed"),), DeliveryCause.CHECK_FAILED)),
            ("c", Failure((_record("c", "failed"),), DeliveryCause.CHECK_FAILED)),
        ]
    )

    assert answer.choice == "failure"
    run.visit = replace(_visit(), markers=())
    assert [record["repo"] for record in run.visit_records()] == ["acme/b", "acme/c", "acme/a"]
    assert sink.markers() == {}


def test_a_conflicting_repository_hands_on_a_record_of_its_conflict_first() -> None:
    answer, _, run = _combine(
        [
            ("a", Waiting("checks", DeliveryCause.CHECKS_PENDING, _record("a", "wait"))),
            ("b", Conflict("acme/b#2 is dirty", DeliveryCause.MERGE_CONFLICT)),
        ]
    )

    assert answer.choice == "conflict"
    run.visit = replace(_visit(), markers=())
    assert [(r["repo"], r["decision"]) for r in run.visit_records()] == [("acme/b", "conflict"), ("acme/a", "wait")]
    assert run.visit_records()[0]["detail"] == "acme/b#2 is dirty"


def test_pending_while_any_repository_is_unprepared_and_none_lands() -> None:
    landings: list[str] = []

    answer, sink = _fold(
        [
            ("a", _ready("ra", landings)),
            ("b", Waiting("checks running", DeliveryCause.CHECKS_PENDING)),
            ("c", Landed("rc")),
        ]
    )

    assert answer.choice == "pending"
    assert landings == []
    assert sink.landed() == ["acme/c"]  # a repository already landed is handed on whatever the pass answers


def test_every_prepared_repository_lands_in_landing_order() -> None:
    run, sink = _run()
    unranked_b, unranked_a = _repo(run, "b"), _repo(run, "a")
    second, first = _repo(run, "z", 2.0), _repo(run, "y", 1.0)
    stepped: list[tuple[RepoLanding, RepoState]] = [
        (unranked_b, _ready("rb")),
        (second, _ready("rz")),
        (unranked_a, _ready("ra")),
        (first, _ready("ry")),
    ]

    answer = asyncio.run(combine(run, stepped))

    assert answer.choice == "landed"
    assert sink.landed() == ["acme/y", "acme/z", "acme/a", "acme/b"]
    assert [r.repo for r in in_landing_order([unranked_b, second, unranked_a, first])] == sink.landed()


def test_a_refusal_after_a_landing_answers_pending_and_leaves_the_landed_repository_standing() -> None:
    run, sink = _run()
    stepped: list[tuple[RepoLanding, RepoState]] = [
        (_repo(run, "lib", 1.0), _ready("rlib")),
        (_repo(run, "app", 2.0), _refused("merge of acme/app#1 did not land")),
    ]

    answer = asyncio.run(combine(run, stepped))

    assert answer.choice == "pending"
    assert sink.landed() == ["acme/lib"]
    assert "merge of acme/app#1 did not land" in answer.log


def test_an_open_park_waits_without_landing_a_prepared_repository() -> None:
    answer, sink = _fold([("a", AwaitingMerge(7)), ("b", _ready("rb"))])
    assert answer.choice == "awaiting-merge"
    assert sink.landed() == []


def test_park_callback_waits_and_does_not_touch_later_repository() -> None:
    calls: list[str] = []

    async def park() -> AwaitingMerge:
        calls.append("park")
        return AwaitingMerge(7)

    answer, sink = _fold([("a", Ready(park)), ("b", _ready("later", calls))])

    assert answer.choice == "awaiting-merge"
    assert calls == ["park"]
    assert sink.landed() == []


def test_no_code_callback_continues_to_the_next_repository() -> None:
    calls: list[str] = []

    async def no_code() -> NoCode:
        calls.append("no-code")
        return NoCode()

    answer, sink = _fold([("a", Ready(no_code)), ("b", _ready("later", calls))])

    assert answer.choice == "landed"
    assert calls == ["no-code", "later"]
    assert sink.landed() == ["acme/b"]


def test_unprepared_sibling_prevents_park_callback_effects() -> None:
    calls: list[str] = []

    async def park() -> AwaitingMerge:
        calls.append("park")
        return AwaitingMerge(7)

    answer, sink = _fold([("a", Ready(park)), ("b", Waiting("checks", DeliveryCause.CHECKS_PENDING))])

    assert answer.choice == "pending"
    assert calls == []
    assert sink.effects == []
