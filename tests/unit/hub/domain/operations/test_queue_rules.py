"""The queue's rules (unit tier) — per-list ranking, reorder membership, and grouping — pinned by
value over loaded chunks, positions, and edges: no repository, no clock."""

from __future__ import annotations

import itertools
import math
from datetime import UTC, datetime

import pytest

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, DependencyEdge, PauseFact, RouteCreatedFact
from winter_fleet.hub.domain.chunk.ports.queue import QueueList
from winter_fleet.hub.domain.chunk.ports.record import QueueKey
from winter_fleet.hub.domain.kernel.pagination import encode_cursor
from winter_fleet.hub.domain.operations.queue import (
    ChunkNotGroupable,
    ContradictoryPlacement,
    DuplicateReorderIds,
    EqualPlacementBounds,
    FoldWouldCloseCycle,
    Landing,
    NotInList,
    PlaceAfter,
    PlaceBefore,
    PlaceBetween,
    PlaceFront,
    PlaceInGap,
    Placement,
    PlacementBoundsReversed,
    PlacementGapNotAdjacent,
    PlacementIntent,
    QueueRanking,
    SelfAnchoredMove,
    merge_targets,
    moved_between,
    plan_group,
    replacement_order,
    require_anchor_among,
    require_groupable,
    resolve_landing,
    urgencies_moved,
)
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.model import UrgencyId
from winter_fleet.hub.domain.urgency.order import OrderMove, Placed, UrgencyOrder

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_PROMOTED = datetime(2026, 2, 1, tzinfo=UTC)


def _chunk(chunk_id: str, *, minted_at: datetime = _T0) -> Chunk:
    return Chunk(chunk_id=chunk_id, graph_id="gr_1", work_refs=[], minted_at=minted_at)


def _key(chunk_id: str, *, project_id: ProjectId | None = None) -> QueueKey:
    return QueueKey(chunk_id=chunk_id, project_id=project_id, minted_at=_T0)


_A, _B, _C = _chunk("chk_a"), _chunk("chk_b"), _chunk("chk_c")
_KA, _KB, _KC = _key("chk_a"), _key("chk_b"), _key("chk_c")
_N, _R = _chunk("chk_n"), _chunk("chk_r")
_STATUSES = {
    "chk_a": ChunkStatus.READY,
    "chk_b": ChunkStatus.READY,
    "chk_c": ChunkStatus.READY,
    "chk_n": ChunkStatus.NOT_READY,
    "chk_r": ChunkStatus.RUNNING,
}


# --- Ranking ------------------------------------------------------------------


def test_effective_position_is_explicit_then_promotion_then_mint() -> None:
    ranking = QueueRanking(positions={"chk_a": 3.0}, promoted_ats={"chk_a": _PROMOTED, "chk_b": _PROMOTED})
    assert ranking.effective_position(_A) == 3.0
    assert ranking.effective_position(_B) == _PROMOTED.timestamp()
    assert ranking.effective_position(_C) == _T0.timestamp()


def test_order_breaks_a_position_tie_by_chunk_id() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 1.0, "chk_c": 0.0}, promoted_ats={})
    assert [c.chunk_id for c in ranking.ordered([_B, _A, _C])] == ["chk_c", "chk_a", "chk_b"]


def test_tail_is_one_past_the_highest_position_or_zero_for_none() -> None:
    ranking = QueueRanking(positions={"chk_a": 4.0, "chk_b": -2.0}, promoted_ats={})
    assert ranking.tail([_A, _B]) == 5.0
    assert ranking.tail([]) == 0.0


def test_slot_after_lands_on_top_after_the_last_and_on_the_midpoint() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 2.0}, promoted_ats={})
    assert ranking.slot_after([_A, _B], None) == 0.0
    assert ranking.slot_after([], None) == 0.0
    assert ranking.slot_after([_A, _B], _B) == 3.0
    assert ranking.slot_after([_A, _B], _A) == 1.5


def test_slot_after_reports_an_exhausted_gap_for_renormalizing() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": math.nextafter(1.0, math.inf)}, promoted_ats={})
    assert ranking.slot_after([_A, _B], _A) is None


def test_a_page_carries_absolute_positions_and_a_cursor_only_when_more_remain() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 2.0, "chk_c": 3.0}, promoted_ats={})
    first = ranking.page([_KC, _KA, _KB], cursor=None, limit=2)
    assert [(e.key.chunk_id, e.position) for e in first.entries] == [("chk_a", 0), ("chk_b", 1)]
    assert first.next_cursor == encode_cursor(2.0, "chk_b")
    last = ranking.page([_KC, _KA, _KB], cursor=first.next_cursor, limit=2)
    assert [(e.key.chunk_id, e.position) for e in last.entries] == [("chk_c", 2)]
    assert last.next_cursor is None


def test_a_narrowed_page_keeps_whole_order_positions() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 2.0, "chk_c": 3.0}, promoted_ats={})
    keys = [_key("chk_a", project_id=ProjectId("p")), _KB, _key("chk_c", project_id=ProjectId("p"))]
    page = ranking.page(keys, cursor=None, limit=5, project="p")
    assert [(e.key.chunk_id, e.position) for e in page.entries] == [("chk_a", 0), ("chk_c", 2)]


def test_a_page_read_by_chunk_id_resumes_at_the_chunks_rank_now() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 2.0, "chk_c": 3.0}, promoted_ats={})
    first = ranking.page([_KA, _KB, _KC], cursor=None, limit=1, cursor_is_chunk=True)
    assert first.next_cursor == "chk_a"

    moved = QueueRanking(positions={"chk_a": 2.5, "chk_b": 2.0, "chk_c": 3.0}, promoted_ats={})
    page = moved.page([_KA, _KB, _KC], cursor="chk_a", limit=2, cursor_is_chunk=True)
    assert ([e.key.chunk_id for e in page.entries], page.next_cursor) == (["chk_c"], None)
    left = ranking.page([_KB, _KC], cursor="chk_a", limit=2, cursor_is_chunk=True)
    assert [e.key.chunk_id for e in left.entries] == ["chk_b", "chk_c"]


def test_a_page_joined_onto_records_drops_an_unresolved_member_and_keeps_positions_and_cursor() -> None:
    ranking = QueueRanking(positions={"chk_a": 1.0, "chk_b": 2.0, "chk_c": 3.0}, promoted_ats={})
    keys = ranking.page([_KA, _KB, _KC], cursor=None, limit=2)
    assert keys.chunk_ids == ["chk_a", "chk_b"]

    page = keys.onto({"chk_b": _B})

    assert [(e.chunk, e.position) for e in page.entries] == [(_B, 1)]
    assert page.next_cursor == keys.next_cursor


def test_a_page_refuses_a_non_positive_limit() -> None:
    with pytest.raises(ValueError, match="limit must be at least 1"):
        QueueRanking(positions={}, promoted_ats={}).page([], cursor=None, limit=0)


# --- Reorder membership -------------------------------------------------------


def test_a_replacement_puts_the_named_first_then_the_rest_in_current_order() -> None:
    ordered = replacement_order(QueueList.READY, [_A, _B, _C], [_C, _A], _STATUSES)
    assert [c.chunk_id for c in ordered] == ["chk_c", "chk_a", "chk_b"]


def test_a_replacement_refuses_a_repeated_chunk_before_an_outsider() -> None:
    with pytest.raises(DuplicateReorderIds, match=r"^chunk_ids must not repeat$"):
        replacement_order(QueueList.READY, [_A], [_N, _N], _STATUSES)


def test_a_reorder_naming_a_chunk_from_the_other_list_says_where_it_is() -> None:
    with pytest.raises(NotInList) as excinfo:
        replacement_order(QueueList.READY, [_A, _B], [_N], _STATUSES)
    assert str(excinfo.value) == "chunk chk_n is not in the ready list (it is not_ready)"
    with pytest.raises(NotInList) as excinfo:
        replacement_order(QueueList.NOT_READY, [], [_A], _STATUSES)
    assert str(excinfo.value) == "chunk chk_a is not in the not_ready list (it is ready)"


def test_a_reorder_naming_a_chunk_in_neither_list_names_only_the_expected_one() -> None:
    with pytest.raises(NotInList) as excinfo:
        replacement_order(QueueList.READY, [_A], [_R], _STATUSES)
    assert str(excinfo.value) == "chunk chk_r is not in the ready list"
    assert excinfo.value.actual is None


def test_a_reposition_admits_a_top_anchor_or_one_among_the_other_members() -> None:
    require_anchor_among(QueueList.READY, [_A, _B], None, _STATUSES)
    require_anchor_among(QueueList.READY, [_A, _B], _B.chunk_id, _STATUSES)


def test_a_reposition_refuses_an_anchor_outside_the_other_members() -> None:
    with pytest.raises(NotInList) as excinfo:
        require_anchor_among(QueueList.READY, [_A], _C.chunk_id, _STATUSES)
    assert excinfo.value.chunk_id == "chk_c"
    assert excinfo.value.expected is QueueList.READY


# --- Landing ------------------------------------------------------------------


def _ranked(**positions: float) -> QueueRanking:
    return QueueRanking(positions={f"chk_{k}": v for k, v in positions.items()}, promoted_ats={})


def _land(ranking: QueueRanking, *, after: str | None = None, to_top: bool = False) -> Landing:
    return resolve_landing(
        ranking,
        QueueList.READY,
        [_A, _B, _C],
        chunk_id="chk_n",
        placement=Placement(after_chunk_id=after, to_top=to_top),
        statuses=_STATUSES,
    )


def test_a_placement_admits_an_anchor_or_the_top_alone() -> None:
    assert Placement(after_chunk_id="chk_a").to_top is False
    assert Placement(to_top=True).after_chunk_id is None
    assert Placement() == Placement(after_chunk_id=None, to_top=False)


def test_a_placement_refuses_an_anchor_together_with_the_top() -> None:
    with pytest.raises(ContradictoryPlacement):
        Placement(after_chunk_id="chk_a", to_top=True)


def test_a_landing_defaults_to_the_tail() -> None:
    assert _land(_ranked(a=1.0, b=2.0, c=3.0)) == Landing(4.0)


def test_a_landing_to_the_top_precedes_the_head() -> None:
    assert _land(_ranked(a=1.0, b=2.0, c=3.0), to_top=True) == Landing(0.0)


def test_a_landing_after_an_anchor_bisects_the_gap() -> None:
    assert _land(_ranked(a=1.0, b=2.0, c=3.0), after="chk_a") == Landing(1.5)


def test_a_landing_whose_gap_is_exhausted_carries_the_renormalized_positions() -> None:
    low = 1.0
    high = math.nextafter(low, 2.0)
    landing = _land(_ranked(a=low, b=high, c=3.0), after="chk_a")
    assert landing.renormalized == (("chk_a", 0.0), ("chk_b", 1.0), ("chk_c", 2.0))
    assert landing.position == 0.5


def test_a_landing_refuses_a_self_anchor_before_an_anchor_outside_the_list() -> None:
    with pytest.raises(SelfAnchoredMove):
        resolve_landing(
            _ranked(),
            QueueList.READY,
            [_A],
            chunk_id="chk_n",
            placement=Placement(after_chunk_id="chk_n"),
            statuses=_STATUSES,
        )


def test_a_landing_refuses_an_anchor_outside_the_list() -> None:
    with pytest.raises(NotInList) as excinfo:
        _land(_ranked(), after="chk_r")
    assert excinfo.value.chunk_id == "chk_r"


# --- Placement ----------------------------------------------------------------

_D, _M = _chunk("chk_d"), _chunk("chk_m")
_LISTS = pytest.mark.parametrize("list_", [QueueList.READY, QueueList.NOT_READY])


def _placed(
    list_: QueueList, ranking: QueueRanking, members: list[Chunk], intent: PlacementIntent, moving: Chunk = _M
) -> list[str]:
    """The list's order once ``moving`` lands by ``intent``, asserting the landing preserved every other member's
    order and wrote no position on a tie with another member."""
    landing = ranking.place(list_, members, moving, intent, _STATUSES)
    others = [c.chunk_id for c in ranking.ordered(c for c in members if c.chunk_id != moving.chunk_id)]
    landed = ranking.landed(moving.chunk_id, landing)
    order = [c.chunk_id for c in landed.ordered(members)]
    assert [chunk_id for chunk_id in order if chunk_id != moving.chunk_id] == others
    assert landing.position not in {landed.effective_position(c) for c in members if c.chunk_id != moving.chunk_id}
    return order


_ABCM = [_A, _B, _C, _M]
_RANKED = _ranked(a=0.0, b=1.0, c=2.0, m=5.0)


@_LISTS
@pytest.mark.parametrize(
    ("intent", "expected"),
    [
        (PlaceFront(), ["chk_m", "chk_a", "chk_b", "chk_c"]),
        (PlaceAfter(_A), ["chk_a", "chk_m", "chk_b", "chk_c"]),
        (PlaceAfter(_C), ["chk_a", "chk_b", "chk_c", "chk_m"]),
        (PlaceBefore(_A), ["chk_m", "chk_a", "chk_b", "chk_c"]),
        (PlaceBefore(_C), ["chk_a", "chk_b", "chk_m", "chk_c"]),
        (PlaceBetween(_A, _B), ["chk_a", "chk_m", "chk_b", "chk_c"]),
        (PlaceBetween(_A, _C), ["chk_a", "chk_m", "chk_b", "chk_c"]),
        (PlaceInGap(None, _A), ["chk_m", "chk_a", "chk_b", "chk_c"]),
        (PlaceInGap(_B, _C), ["chk_a", "chk_b", "chk_m", "chk_c"]),
        (PlaceInGap(_C, None), ["chk_a", "chk_b", "chk_c", "chk_m"]),
    ],
)
def test_each_intent_lands_where_it_names(list_: QueueList, intent: PlacementIntent, expected: list[str]) -> None:
    assert _placed(list_, _RANKED, _ABCM, intent) == expected


@_LISTS
def test_a_bounded_placement_lands_strictly_inside_with_a_hidden_member_keeping_its_order(list_: QueueList) -> None:
    ranking = _ranked(a=0.0, b=1.0, c=4.0, m=5.0)
    assert ranking.place(list_, _ABCM, _M, PlaceBetween(_A, _C), _STATUSES) == Landing(2.0)
    assert _placed(list_, ranking, _ABCM, PlaceBetween(_A, _C)) == ["chk_a", "chk_b", "chk_m", "chk_c"]


@_LISTS
def test_a_bounded_placement_whose_midpoint_is_held_lands_in_an_unoccupied_rank(list_: QueueList) -> None:
    ranking = _ranked(a=0.0, b=1.0, c=2.0, m=5.0)
    landing = ranking.place(list_, _ABCM, _M, PlaceBetween(_A, _C), _STATUSES)
    assert landing.renormalized == ()
    assert 0.0 < landing.position < 2.0
    assert landing.position != 1.0


@_LISTS
def test_bounds_on_equal_ranks_renumber_then_land_strictly_between(list_: QueueList) -> None:
    ranking = _ranked(a=1.0, b=1.0, c=1.0, m=5.0)
    landing = ranking.place(list_, _ABCM, _M, PlaceBetween(_A, _B), _STATUSES)
    assert landing.renormalized == (("chk_a", 0.0), ("chk_b", 1.0), ("chk_c", 2.0))
    assert landing.position == 0.5
    assert _placed(list_, ranking, _ABCM, PlaceBetween(_A, _B)) == ["chk_a", "chk_m", "chk_b", "chk_c"]


@_LISTS
@pytest.mark.parametrize(
    "intent", [PlaceAfter(_A), PlaceBefore(_C), PlaceBetween(_A, _C), PlaceInGap(_A, _B)], ids=type
)
def test_an_exhausted_stretch_renumbers_and_lands_uniquely_inside(list_: QueueList, intent: PlacementIntent) -> None:
    low = 1.0
    mid = math.nextafter(low, 2.0)
    ranking = _ranked(a=low, b=mid, c=math.nextafter(mid, 2.0), m=5.0)
    landing = ranking.place(list_, _ABCM, _M, intent, _STATUSES)
    assert landing.renormalized == (("chk_a", 0.0), ("chk_b", 1.0), ("chk_c", 2.0))
    _placed(list_, ranking, _ABCM, intent)


@_LISTS
@pytest.mark.parametrize("intent", [PlaceFront(), PlaceInGap(None, None)], ids=["front", "gap-head-tail"])
def test_the_only_member_lands_on_the_start(list_: QueueList, intent: PlacementIntent) -> None:
    assert _ranked(m=5.0).place(list_, [_M], _M, intent, _STATUSES) == Landing(0.0)


@_LISTS
@pytest.mark.parametrize(
    ("intent", "expected"),
    [
        (PlaceFront(), ["chk_m", "chk_a"]),
        (PlaceAfter(_A), ["chk_a", "chk_m"]),
        (PlaceBefore(_A), ["chk_m", "chk_a"]),
        (PlaceInGap(None, _A), ["chk_m", "chk_a"]),
        (PlaceInGap(_A, None), ["chk_a", "chk_m"]),
    ],
)
def test_beside_a_singleton_each_edge_lands(list_: QueueList, intent: PlacementIntent, expected: list[str]) -> None:
    assert _placed(list_, _ranked(a=3.0, m=5.0), [_A, _M], intent) == expected


@_LISTS
@pytest.mark.parametrize(
    ("intent", "moving"),
    [
        (PlaceFront(), _A),
        (PlaceAfter(_C), _D),
        (PlaceBefore(_B), _A),
        (PlaceBetween(_A, _C), _B),
        (PlaceInGap(_A, _C), _B),
        (PlaceInGap(None, _B), _A),
        (PlaceInGap(_C, None), _D),
    ],
)
def test_an_already_correct_move_keeps_the_order(list_: QueueList, intent: PlacementIntent, moving: Chunk) -> None:
    ranking = _ranked(a=0.0, b=1.0, c=2.0, d=3.0)
    order = _placed(list_, ranking, [_A, _B, _C, _D], intent, moving=moving)
    assert order == ["chk_a", "chk_b", "chk_c", "chk_d"]


def test_a_gap_whose_edges_are_neighbours_once_the_moving_chunk_is_set_aside_is_admitted() -> None:
    # m sits between a and b; set aside, a and b are neighbours.
    ranking = _ranked(a=0.0, m=0.5, b=1.0)
    assert _placed(QueueList.READY, ranking, [_A, _M, _B], PlaceInGap(_A, _B)) == ["chk_a", "chk_m", "chk_b"]


@_LISTS
@pytest.mark.parametrize(
    "intent",
    [PlaceAfter(_M), PlaceBefore(_M), PlaceBetween(_M, _A), PlaceBetween(_A, _M), PlaceInGap(_M, None)],
    ids=["after", "before", "between-after", "between-before", "gap"],
)
def test_a_self_anchor_is_refused_before_membership(list_: QueueList, intent: PlacementIntent) -> None:
    with pytest.raises(SelfAnchoredMove):
        _ranked().place(list_, [], _M, intent, _STATUSES)


def test_a_self_anchor_reads_as_a_placement_anchor() -> None:
    with pytest.raises(SelfAnchoredMove, match=r"^a placement anchor must not equal chunk_id$"):
        _ranked().place(QueueList.READY, [], _M, PlaceAfter(_M), _STATUSES)


@_LISTS
@pytest.mark.parametrize("intent", [PlaceBetween(_A, _A), PlaceInGap(_A, _A)], ids=["between", "gap"])
def test_equal_bounds_are_refused_before_membership(list_: QueueList, intent: PlacementIntent) -> None:
    with pytest.raises(EqualPlacementBounds) as excinfo:
        _ranked().place(list_, [], _M, intent, _STATUSES)
    assert excinfo.value.chunk_id == "chk_a"


@_LISTS
@pytest.mark.parametrize(
    "intent",
    [PlaceAfter(_D), PlaceBefore(_D), PlaceBetween(_A, _D), PlaceBetween(_D, _A), PlaceInGap(_D, None)],
    ids=["after", "before", "between-after", "between-before", "gap"],
)
def test_an_absent_anchor_is_refused(list_: QueueList, intent: PlacementIntent) -> None:
    with pytest.raises(NotInList) as excinfo:
        _RANKED.place(list_, _ABCM, _M, intent, _STATUSES)
    assert (excinfo.value.chunk_id, excinfo.value.expected, excinfo.value.actual) == ("chk_d", list_, None)


def test_an_anchor_in_the_other_list_is_refused_naming_where_it_is() -> None:
    with pytest.raises(NotInList) as excinfo:
        _RANKED.place(QueueList.READY, _ABCM, _M, PlaceBefore(_N), _STATUSES)
    assert (excinfo.value.chunk_id, excinfo.value.actual) == ("chk_n", QueueList.NOT_READY)


def test_a_moving_chunk_outside_the_list_is_refused() -> None:
    with pytest.raises(NotInList) as excinfo:
        _RANKED.place(QueueList.NOT_READY, [_A, _B], _C, PlaceFront(), _STATUSES)
    assert (excinfo.value.chunk_id, excinfo.value.actual) == ("chk_c", QueueList.READY)


@_LISTS
def test_reversed_bounds_are_refused(list_: QueueList) -> None:
    with pytest.raises(PlacementBoundsReversed) as excinfo:
        _RANKED.place(list_, _ABCM, _M, PlaceBetween(_C, _A), _STATUSES)
    assert (excinfo.value.after_id, excinfo.value.before_id) == ("chk_c", "chk_a")


@_LISTS
@pytest.mark.parametrize(
    ("intent", "edges"),
    [
        (PlaceInGap(_A, _C), ("chk_a", "chk_c")),
        (PlaceInGap(_B, _A), ("chk_b", "chk_a")),
        (PlaceInGap(None, _B), (None, "chk_b")),
        (PlaceInGap(_B, None), ("chk_b", None)),
        (PlaceInGap(None, None), (None, None)),
    ],
)
def test_a_gap_whose_edges_are_not_neighbours_is_refused(
    list_: QueueList, intent: PlacementIntent, edges: tuple[str | None, str | None]
) -> None:
    with pytest.raises(PlacementGapNotAdjacent) as excinfo:
        _RANKED.place(list_, _ABCM, _M, intent, _STATUSES)
    assert (excinfo.value.after_id, excinfo.value.before_id) == edges


# --- Grouping -----------------------------------------------------------------


def test_merge_targets_drop_the_survivor_and_repeats_in_first_named_order() -> None:
    assert merge_targets("chk_a", ["chk_b", "chk_a", "chk_c", "chk_b"]) == ["chk_b", "chk_c"]


def test_a_ready_and_a_not_ready_chunk_both_take_part_in_a_group_at_their_own_status() -> None:
    assert require_groupable("chk_a", ChunkFacts(minted=True, promoted=True)) is ChunkStatus.READY
    assert require_groupable("chk_n", ChunkFacts(minted=True)) is ChunkStatus.NOT_READY


@pytest.mark.parametrize(
    "facts",
    [
        ChunkFacts(minted=True, promoted=True, routes_created=[RouteCreatedFact(created_at=_T0)]),
        ChunkFacts(minted=True, pauses=[PauseFact(paused=True, set_at=_T0, set_by="op")]),
        ChunkFacts(minted=True, stopped=True, stopped_at=_T0),
    ],
    ids=["running", "paused", "stopped"],
)
def test_a_group_refuses_a_chunk_outside_the_pre_claim_window(facts: ChunkFacts) -> None:
    with pytest.raises(ChunkNotGroupable):
        require_groupable("chk_x", facts)


def _edge(dependent: str, prerequisite: str) -> DependencyEdge:
    return DependencyEdge(
        dependency_id=f"dep_{dependent}_{prerequisite}",
        dependent_chunk_id=dependent,
        prerequisite_chunk_id=prerequisite,
        declared_at=_T0,
        declared_by="op",
    )


def test_a_fold_that_would_close_a_cycle_is_refused() -> None:
    # c depends on a; a depends on b. Folding b into c makes a depend on c: a cycle.
    standing = [_edge("chk_c", "chk_a"), _edge("chk_a", "chk_b")]
    with pytest.raises(FoldWouldCloseCycle) as excinfo:
        plan_group(standing, "chk_c", ["chk_b"])
    assert excinfo.value.folded_chunk_ids == ["chk_b"]


def test_a_fold_carries_the_folded_chunks_edges_onto_the_survivor() -> None:
    plan = plan_group([_edge("chk_x", "chk_b")], "chk_a", ["chk_b"])
    assert [(m.dependent_chunk_id, m.prerequisite_chunk_id) for m in plan.mint_by_target["chk_b"]] == [
        ("chk_x", "chk_a")
    ]


@pytest.mark.parametrize(
    ("after", "moved"),
    [
        ([_A, _B, _C, _D], []),
        ([_D, _A, _B, _C], [_D]),
        ([_B, _C, _D, _A], [_A]),
        ([_B, _A, _D, _C], [_B, _D]),
        ([_D, _C, _B, _A], [_D, _C, _B]),
    ],
)
def test_moved_between_names_the_fewest_chunks_whose_move_makes_the_order(
    after: list[Chunk], moved: list[Chunk]
) -> None:
    assert moved_between([_A, _B, _C, _D], after) == moved


def test_any_selection_whose_own_order_changed_holds_a_moved_chunk() -> None:
    before = [_A, _B, _C, _D, _M]
    for after in itertools.permutations(before):
        moved = {chunk.chunk_id for chunk in moved_between(before, after)}
        for size in range(2, len(before) + 1):
            for selection in itertools.combinations(before, size):
                if [chunk for chunk in after if chunk in selection] != list(selection):
                    assert moved & {chunk.chunk_id for chunk in selection}


def _urgency_order(*ids: str) -> UrgencyOrder:
    return UrgencyOrder.of((Placed(UrgencyId(id_), id_, float(place)) for place, id_ in enumerate(ids)), 1)


@pytest.mark.parametrize(
    ("after", "moving", "carried", "moved"),
    [
        ("cabd", "c", "abc", "c"),
        ("cabd", "c", "abd", ""),
        ("bacd", "a", "ab", "a"),
        ("cabd", None, "abc", "c"),
        ("dabc", None, "abc", ""),
        ("bacd", None, "cd", ""),
    ],
)
def test_a_reorder_moves_the_urgencies_whose_ready_chunks_passed_anothers(
    after: str, moving: str | None, carried: str, moved: str
) -> None:
    move = OrderMove(_urgency_order(*"abcd"), _urgency_order(*after), None if moving is None else UrgencyId(moving))
    assert urgencies_moved(move, {UrgencyId(id_) for id_ in carried}) == set(moved)
