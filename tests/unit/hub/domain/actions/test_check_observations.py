"""Durable empty observations are scoped to the repository, revision and visit epoch."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from tests.support.land_action_doubles import _row  # pyright: ignore[reportPrivateUsage]
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.domain.actions.check_observations import (
    Eligibility,
    eligibility,
    marker_content,
    marker_name,
    missing_checks,
    observation,
    overtaken_by_checks,
    superseded_name,
    timeout_observation,
)
from winter_fleet.hub.domain.artifact.model import StoredArtifact


def test_observation_scoping_and_historical_timeout() -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    marker = _row(
        ArtifactKind.ASSET, marker_name("re_1", "sha1"), marker_content("org/repo", "fast-forward", "sha1", now)
    )
    assert observation((marker,), 1, "re_1", "sha1") == now
    assert observation((marker,), 2, "re_1", "sha1") is None
    assert observation((marker,), 1, "re_1", "sha2") is None
    assert observation((marker,), 1, "re_2", "sha1") is None
    assert timeout_observation((marker,), "other", 1) is None
    assert timeout_observation((replace(marker, epoch=2),), marker.node_id, 1) is None
    result = timeout_observation((marker,), marker.node_id, 1)
    assert result is not None and result.cause == EscalationCause.MISSING_CHECKS
    assert "sha1" in result.detail and now.isoformat() in result.detail
    assert "overall deadline expired" in result.detail


def test_a_superseded_observation_no_longer_times_out_as_missing_checks() -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)

    def observed(sha: str) -> StoredArtifact:
        return _row(ArtifactKind.ASSET, marker_name("re_1", sha), marker_content("org/repo", "fast-forward", sha, now))

    first, second = observed("sha1"), observed("sha2")
    read = _row(ArtifactKind.ASSET, superseded_name("re_1", "sha1"), "sha1")
    newest = timeout_observation((first, second), first.node_id, 1)
    assert newest is not None and "sha2" in newest.detail
    assert overtaken_by_checks((first, second), 1, "re_1") == ("sha1", "sha2")
    assert overtaken_by_checks((first, second, read), 1, "re_1") == ("sha2",)
    assert overtaken_by_checks((first,), 1, "re_2") == ()
    assert overtaken_by_checks((first,), 2, "re_1") == ()
    assert timeout_observation((first, read), first.node_id, 1) is None
    left = timeout_observation((first, second, read), first.node_id, 1)
    assert left is not None and "sha2" in left.detail


def test_observation_uses_first_marker_in_current_epoch() -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    name = marker_name("re_1", "sha1")
    old = _row(ArtifactKind.ASSET, name, marker_content("org/repo", "fast-forward", "sha1", now))
    first = replace(old, epoch=2, data=marker_content("org/repo", "fast-forward", "sha1", now + timedelta(minutes=1)))
    later = replace(first, data=marker_content("org/repo", "fast-forward", "sha1", now + timedelta(minutes=5)))
    assert observation((old, first, later), 2, "re_1", "sha1") == now + timedelta(minutes=1)


@pytest.mark.parametrize("grace", [timedelta(seconds=30), None])
def test_missing_checks_remedy_names_captured_terms(grace: timedelta | None) -> None:
    detail = missing_checks("org/repo", "fast-forward", "sha", datetime(2026, 1, 2, tzinfo=UTC), grace=grace).detail
    assert "strict (allow_no_ci=false)" in detail
    assert "Configure CI checks" in detail
    assert "explicitly enable allow_no_ci" in detail
    assert "requeue to capture the new terms" in detail


def test_missing_checks_names_the_grace_in_force_and_the_field_that_sets_it() -> None:
    detail = missing_checks(
        "org/repo", "fast-forward", "sha", datetime(2026, 1, 2, tzinfo=UTC), grace=timedelta(seconds=45)
    ).detail
    assert "after the 45-second grace period (no_ci_grace_seconds)" in detail
    assert "overall deadline" not in detail


def test_eligibility_decisions_are_scoped_and_require_a_current_empty_read() -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    marker = _row(
        ArtifactKind.ASSET, marker_name("re_1", "sha1"), marker_content("org/repo", "fast-forward", "sha1", now)
    )

    def decide(
        *,
        green: bool = False,
        empty: bool = True,
        allow: bool = False,
        epoch: int = 1,
        sha: str = "sha1",
        at: datetime = now,
        grace: timedelta = timedelta(minutes=10),
    ) -> Eligibility:
        return eligibility(
            green=green,
            empty=empty,
            allow_no_ci=allow,
            markers=(marker,),
            epoch=epoch,
            repository="re_1",
            sha=sha,
            now=at,
            grace=grace,
        ).outcome

    assert decide(green=True, empty=False) is Eligibility.ELIGIBLE
    assert decide(empty=False, allow=True, at=now + timedelta(hours=1)) is Eligibility.INELIGIBLE
    assert decide(allow=True) is Eligibility.ELIGIBLE
    assert decide(epoch=2) is Eligibility.RECORD
    assert decide(sha="sha2") is Eligibility.RECORD
    assert decide(at=now + timedelta(minutes=9, seconds=59)) is Eligibility.WAIT
    assert decide(at=now + timedelta(minutes=10)) is Eligibility.ESCALATE
    assert decide(at=now + timedelta(seconds=29), grace=timedelta(seconds=30)) is Eligibility.WAIT
    assert decide(at=now + timedelta(seconds=30), grace=timedelta(seconds=30)) is Eligibility.ESCALATE


@pytest.mark.parametrize("marker_naive,now_naive", [(True, False), (False, True), (True, True), (False, False)])
@pytest.mark.parametrize("minutes,outcome", [(9, Eligibility.WAIT), (10, Eligibility.ESCALATE)])
def test_eligibility_coerces_observation_and_now_to_utc(
    marker_naive: bool, now_naive: bool, minutes: int, outcome: Eligibility
) -> None:
    first = datetime(2026, 1, 2, tzinfo=UTC)
    stamp = first.replace(tzinfo=None) if marker_naive else first.astimezone(timezone(timedelta(hours=2)))
    marker = _row(
        ArtifactKind.ASSET,
        marker_name("re_1", "sha1"),
        f'{{"at": "{stamp.isoformat()}"}}',
    )
    now = first + timedelta(minutes=minutes)
    if now_naive:
        now = now.replace(tzinfo=None)
    decision = eligibility(
        green=False,
        empty=True,
        allow_no_ci=False,
        markers=(marker,),
        epoch=1,
        repository="re_1",
        sha="sha1",
        now=now,
        grace=timedelta(minutes=10),
    )
    assert decision.outcome is outcome
    if outcome is Eligibility.ESCALATE:
        assert decision.first == first
        assert decision.first is not None and decision.first.tzinfo is not None
