"""How many times ``land`` re-runs a failed check inherited from the base on one head: its node's ``ci_reruns``,
each re-run recorded under a numbered marker, the unnumbered one reading as the first (unit tier)."""

from __future__ import annotations

import pytest

from tests.support.github_double import check
from tests.support.land_action_doubles import (
    _SUBMITTED,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _WIDGET,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _forge,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _land,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _visit,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
)
from winter_fleet.hub.delivery.actions.landing.checks import rerun_marker, reruns_of
from winter_fleet.hub.forge.landing import Check, CheckOutcome


def _failing(name: str = "build") -> Check:
    return check(name, CheckOutcome.FAILED, "failure", id="1", details_url="https://ci/1")


def test_the_first_rerun_marker_carries_no_ordinal_and_later_ones_do() -> None:
    assert rerun_marker("acme/w", "build", "abc", 1) == "ci-rerun/acme/w/build/abc"
    assert rerun_marker("acme/w", "build", "abc", 3) == "ci-rerun/acme/w/build/abc/3"


def test_reruns_count_the_unbroken_ordinals_from_one_for_that_check_and_head() -> None:
    names = frozenset(
        {
            rerun_marker("acme/w", "build", "abc", 1),
            rerun_marker("acme/w", "build", "abc", 2),
            rerun_marker("acme/w", "build", "def", 3),
            rerun_marker("acme/w", "lint", "abc", 1),
        }
    )
    assert reruns_of(names, "acme/w", "build", "abc") == 2
    assert reruns_of(names, "acme/w", "build", "def") == 0


@pytest.mark.parametrize("ci_reruns", [0, 1, 3])
def test_an_inherited_failure_is_re_run_the_node_s_count_of_times_on_one_head_then_answers_inherited_failure(
    ci_reruns: int,
) -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    markers: tuple[str, ...] = ()
    for ordinal in range(1, ci_reruns + 1):
        answer, sink = _land(double, _visit(markers=markers, ci_reruns=ci_reruns))
        assert answer.choice == "pending"
        markers += tuple(name for name in sink.markers() if name.startswith("ci-rerun/"))
        assert len(markers) == ordinal
    answer, sink = _land(double, _visit(markers=markers, ci_reruns=ci_reruns))
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == [(_WIDGET, {"id": "1"})] * ci_reruns


def test_a_visit_holding_one_unnumbered_rerun_marker_is_not_re_run_again_at_the_default() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    answer, _ = _land(double, _visit(markers=(f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}",), ci_reruns=1))
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == []


def test_a_visit_holding_one_unnumbered_rerun_marker_is_re_run_as_the_second_under_a_larger_count() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    answer, sink = _land(double, _visit(markers=(f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}",), ci_reruns=2))
    assert answer.choice == "pending"
    assert sink.markers()[f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}/2"] == _SUBMITTED
