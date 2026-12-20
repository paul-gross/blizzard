"""The float-slot arithmetic an explicitly ordered list moves by (unit tier)."""

from __future__ import annotations

import math

from winter_fleet.hub.domain.kernel.float_slots import (
    Slot,
    land_after,
    land_between,
    renumbered,
    slot_after,
    slot_between,
)


def test_the_first_member_of_an_empty_list_takes_the_start() -> None:
    assert slot_after([], None, start=1.0) == 1.0
    assert slot_after([], None, start=0.0) == 0.0


def test_the_top_is_one_before_the_first() -> None:
    assert slot_after([3.0, 4.0], None, start=1.0) == 2.0


def test_the_tail_is_one_past_the_last() -> None:
    assert slot_after([1.0, 2.0], 1, start=1.0) == 3.0


def test_between_two_members_is_their_midpoint() -> None:
    assert slot_after([1.0, 2.0], 0, start=1.0) == 1.5


def test_a_spent_gap_answers_none() -> None:
    assert slot_after([1.0, math.nextafter(1.0, 2.0)], 0, start=1.0) is None


def test_renumbered_counts_from_the_start() -> None:
    assert renumbered(3, start=1.0) == (1.0, 2.0, 3.0)
    assert renumbered(2, start=0.0) == (0.0, 1.0)
    assert renumbered(0, start=1.0) == ()


def test_landing_in_a_held_gap_renumbers_nothing() -> None:
    assert land_after([1.0, 2.0], 0, start=1.0) == Slot(1.5)


def test_landing_in_a_spent_gap_renumbers_then_takes_the_midpoint() -> None:
    spent = [1.0, math.nextafter(1.0, 2.0), 3.0]
    assert land_after(spent, 0, start=1.0) == Slot(1.5, (1.0, 2.0, 3.0))
    assert land_after(spent, 0, start=0.0) == Slot(0.5, (0.0, 1.0, 2.0))


def test_between_the_edges_of_an_empty_list_is_the_start() -> None:
    assert slot_between([], None, None, start=0.0) == 0.0


def test_between_the_head_edge_and_the_first_is_one_before_it() -> None:
    assert slot_between([3.0, 4.0], None, 0, start=0.0) == 2.0


def test_between_the_last_and_the_tail_edge_is_one_past_it() -> None:
    assert slot_between([3.0, 4.0], 1, None, start=0.0) == 5.0


def test_between_bounds_with_members_hidden_between_is_their_midpoint() -> None:
    assert slot_between([0.0, 1.0, 4.0], 0, 2, start=0.0) == 2.0


def test_an_occupied_midpoint_lands_in_the_widest_unoccupied_stretch_between_the_bounds() -> None:
    assert slot_between([0.0, 2.0, 3.0, 4.0], 0, 3, start=0.0) == 1.0


def test_unoccupied_stretches_of_equal_width_take_the_lowest() -> None:
    assert slot_between([0.0, 1.0, 2.0], 0, 2, start=0.0) == 0.5


def test_bounds_on_equal_positions_answer_none() -> None:
    assert slot_between([1.0, 1.0], 0, 1, start=0.0) is None


def test_land_between_renumbers_bounds_on_equal_positions_then_lands_strictly_inside() -> None:
    assert land_between([1.0, 1.0, 1.0], 0, 1, start=0.0) == Slot(0.5, (0.0, 1.0, 2.0))


def test_land_between_renumbers_a_spent_stretch_with_hidden_members_then_lands_strictly_inside() -> None:
    low = 1.0
    hidden = math.nextafter(low, 2.0)
    high = math.nextafter(hidden, 2.0)
    slot = land_between([low, hidden, high, 5.0], 0, 2, start=0.0)
    assert slot.renumbered == (0.0, 1.0, 2.0, 3.0)
    assert 0.0 < slot.position < 2.0
    assert slot.position not in slot.renumbered


def test_land_between_keeps_a_held_stretch_without_renumbering() -> None:
    assert land_between([0.0, 1.0, 4.0], 0, 2, start=0.0) == Slot(2.0)
