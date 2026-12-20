"""Which cause a ``land`` pass's findings carry over to a repository other than the one that decided the visit: a
visit-wide cause is every unfinished repository's, one repository's own cause is never another's (unit tier)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.support.land_action_doubles import (
    _GADGET,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _WIDGET,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _Sink,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _visit,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
)
from winter_fleet.hub.delivery.actions.landing.findings import DeliveryCause, timeout_opening, unread_record
from winter_fleet.hub.delivery.actions.landing.repo import LandingRun


def _decided_by(cause: DeliveryCause) -> LandingRun:
    run = LandingRun(_visit((_WIDGET, _GADGET)), _Sink())
    run.records[_WIDGET] = unread_record(_WIDGET, cause, "what the widget read")
    run.decided_by((_WIDGET,))
    return run


@pytest.mark.parametrize(
    "cause",
    [DeliveryCause.MERGE_CONFLICT, DeliveryCause.CHECKS_PENDING, DeliveryCause.CREDENTIAL],
    ids=["merge-conflict", "checks-pending", "credential"],
)
def test_a_repository_s_own_cause_leaves_the_unstepped_ones_held_naming_it(cause: DeliveryCause) -> None:
    assert _decided_by(cause).visit_cause() == (DeliveryCause.HELD, f"{_WIDGET} decided this visit with `{cause}`")


@pytest.mark.parametrize(
    "cause",
    [DeliveryCause.FORGE_SILENT, DeliveryCause.LAND_ERROR, DeliveryCause.VISIT_REFUSED],
    ids=["forge-silent", "land-error", "visit-refused"],
)
def test_a_visit_wide_cause_carries_over_to_the_unstepped_ones(cause: DeliveryCause) -> None:
    assert _decided_by(cause).visit_cause() == (cause, "what the widget read")


def test_an_end_on_one_repository_s_cause_leaves_a_ready_one_held() -> None:
    run = LandingRun(_visit((_WIDGET, _GADGET)), _Sink())
    run.records[_GADGET] = unread_record(_GADGET, DeliveryCause.HELD)

    run.end(DeliveryCause.CREDENTIAL, "acme/widget: the forge rejected the credential")

    assert run.records[_GADGET]["cause"] == DeliveryCause.HELD
    assert "`credential`" in run.records[_GADGET]["detail"]
    assert run.visit_cause()[0] == DeliveryCause.HELD


def test_an_end_on_a_visit_wide_cause_names_it_for_a_ready_one() -> None:
    run = LandingRun(_visit((_WIDGET, _GADGET)), _Sink())
    run.records[_GADGET] = unread_record(_GADGET, DeliveryCause.HELD)

    run.end(DeliveryCause.FORGE_SILENT, "timed out")

    assert run.records[_GADGET]["cause"] == DeliveryCause.FORGE_SILENT
    assert run.visit_cause() == (DeliveryCause.FORGE_SILENT, "timed out")


@pytest.mark.parametrize(("seconds", "waited"), [(33, "33s"), (90, "1m"), (10_860, "3h 1m")])
def test_a_timeout_opens_with_the_time_waited(seconds: int, waited: str) -> None:
    opening = timeout_opening(timedelta(seconds=seconds), [])

    assert opening.startswith(f"The poll timed out after waiting {waited}.")
