"""``CredentialRenewalPass`` — renewal off the tick, claimed before it fires (unit tier, real
sqlite store, scriptable ``FakeCredentialRenewer``): the claim/outcome write order, its
failure cases, and that a renewal blocked on its own driver never delays a concurrent tick."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeCredentialRenewer,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
    serving,
)
from winter_fleet.foundation.clock import FixedClock, SystemMonotonicClock
from winter_fleet.foundation.credential_renewal import RenewalFailureReason, RenewalResult
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.loop.periodic_pass_driver import PeriodicPassDriver
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.subscriptions.credential_renewer import RenewalOutcome
from winter_fleet.runner.usage.credential_renewal import CredentialRenewalPass, RenewableSubscription
from winter_fleet.runner.usage.repository import CredentialRenewalSummary, IWriteCredentialRenewalRepository

_NOW = datetime(2026, 10, 5, 12, 0, 0, tzinfo=UTC)
_SLUG = "codex"
_INTERVAL = 300


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _pass(
    store: IWriteCredentialRenewalRepository, renewer: FakeCredentialRenewer, clock: FixedClock, *, slug: str = _SLUG
) -> CredentialRenewalPass:
    return CredentialRenewalPass(
        subscriptions=(RenewableSubscription(slug=slug, sample_interval_seconds=_INTERVAL, renewer=renewer),),
        renewals=store,
        clock=clock,
    )


class _FailingWrites:
    """The real store, except the named write raises — the commit that fails mid-pass."""

    def __init__(self, store: SqlAlchemyRunnerStore, *, failing: str) -> None:
        self._store = store
        self._failing = failing

    def _refuse(self, name: str) -> None:
        if name == self._failing:
            raise RuntimeError(f"{name} failed")

    def last_credential_renewal_claim_at(self, slug: str) -> datetime | None:
        return self._store.last_credential_renewal_claim_at(slug)

    def latest_credential_renewals_by_slug(self, slugs: Sequence[str]) -> dict[str, CredentialRenewalSummary]:
        return self._store.latest_credential_renewals_by_slug(slugs)

    def claim_credential_renewal(self, *, slug: str, claimed_at: datetime) -> int:
        self._refuse("claim_credential_renewal")
        return self._store.claim_credential_renewal(slug=slug, claimed_at=claimed_at)

    def record_credential_renewal_outcome(
        self, *, claim_id: int, outcome: RenewalOutcome, recorded_at: datetime
    ) -> None:
        self._refuse("record_credential_renewal_outcome")
        self._store.record_credential_renewal_outcome(claim_id=claim_id, outcome=outcome, recorded_at=recorded_at)

    def prune_credential_renewals(self, *, now: datetime, retention: timedelta) -> int:
        self._refuse("prune_credential_renewals")
        return self._store.prune_credential_renewals(now=now, retention=retention)


def test_a_due_renewal_is_claimed_then_renewed_and_its_outcome_recorded(tmp_path: Path) -> None:
    store = _store(tmp_path)
    claims_seen_by_renew: list[datetime | None] = []
    renewer = FakeCredentialRenewer(
        on_renew=lambda: claims_seen_by_renew.append(store.last_credential_renewal_claim_at(_SLUG))
    )

    _pass(store, renewer, FixedClock(_NOW)).run()

    assert claims_seen_by_renew == [_NOW]  # the claim was committed before the renewal fired
    summary = store.latest_credential_renewals_by_slug([_SLUG])[_SLUG]
    assert (summary.attempted_at, summary.result, summary.failure_reason) == (_NOW, RenewalResult.RENEWED, None)


def test_a_failed_renewal_records_its_typed_reason(tmp_path: Path) -> None:
    store = _store(tmp_path)
    renewer = FakeCredentialRenewer(outcome=RenewalOutcome(RenewalResult.FAILED, RenewalFailureReason.TIMED_OUT))

    _pass(store, renewer, FixedClock(_NOW)).run()

    summary = store.latest_credential_renewals_by_slug([_SLUG])[_SLUG]
    assert (summary.result, summary.failure_reason) == (RenewalResult.FAILED, RenewalFailureReason.TIMED_OUT)


def test_a_not_due_check_writes_nothing_and_never_renews(tmp_path: Path) -> None:
    store = _store(tmp_path)
    renewer = FakeCredentialRenewer(due=False)

    _pass(store, renewer, FixedClock(_NOW)).run()

    assert renewer.due_calls == 1
    assert renewer.renew_calls == 0
    assert store.last_credential_renewal_claim_at(_SLUG) is None
    assert store.latest_credential_renewals_by_slug([_SLUG]) == {}


def test_a_failed_claim_write_never_calls_the_renewer(tmp_path: Path) -> None:
    store = _store(tmp_path)
    renewer = FakeCredentialRenewer()

    _pass(_FailingWrites(store, failing="claim_credential_renewal"), renewer, FixedClock(_NOW)).run()  # must not raise

    assert renewer.renew_calls == 0
    assert store.last_credential_renewal_claim_at(_SLUG) is None


def test_a_failed_outcome_write_leaves_the_claim_standing_so_no_renewal_repeats_inside_the_cadence(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    renewer = FakeCredentialRenewer()
    clock = FixedClock(_NOW)
    renewal_pass = _pass(_FailingWrites(store, failing="record_credential_renewal_outcome"), renewer, clock)

    renewal_pass.run()  # must not raise
    assert renewer.renew_calls == 1

    clock.advance(timedelta(seconds=_INTERVAL - 1))
    renewal_pass.run()

    assert renewer.renew_calls == 1  # the standing claim anchors the cadence
    summary = store.latest_credential_renewals_by_slug([_SLUG])[_SLUG]
    assert (summary.attempted_at, summary.result, summary.failure_reason) == (
        _NOW,
        RenewalResult.UNRECORDED,
        None,
    )


def test_a_renewal_repeats_only_on_the_slugs_own_cadence(tmp_path: Path) -> None:
    store = _store(tmp_path)
    renewer = FakeCredentialRenewer()
    clock = FixedClock(_NOW)
    renewal_pass = _pass(store, renewer, clock)

    renewal_pass.run()
    clock.advance(timedelta(seconds=_INTERVAL - 1))
    renewal_pass.run()
    assert (renewer.due_calls, renewer.renew_calls) == (1, 1)  # gated before the due check

    clock.advance(timedelta(seconds=1))
    renewal_pass.run()
    assert renewer.renew_calls == 2


def test_one_slugs_failure_never_skips_the_next(tmp_path: Path) -> None:
    store = _store(tmp_path)

    def _boom() -> None:
        raise RuntimeError("renewer broke its contract")

    broken = FakeCredentialRenewer(on_renew=_boom)
    healthy = FakeCredentialRenewer()
    renewal_pass = CredentialRenewalPass(
        subscriptions=(
            RenewableSubscription(slug="broken", sample_interval_seconds=_INTERVAL, renewer=broken),
            RenewableSubscription(slug=_SLUG, sample_interval_seconds=_INTERVAL, renewer=healthy),
        ),
        renewals=store,
        clock=FixedClock(_NOW),
    )

    renewal_pass.run()  # must not raise

    renewals = store.latest_credential_renewals_by_slug(["broken", _SLUG])
    assert renewals["broken"].result is RenewalResult.UNRECORDED
    assert renewals[_SLUG].result is RenewalResult.RENEWED


def test_a_renewal_blocked_on_its_driver_never_delays_a_concurrent_tick(tmp_path: Path) -> None:
    store = _store(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def _block() -> None:
        entered.set()
        release.wait(10)

    renewer = FakeCredentialRenewer(on_renew=_block)
    driver = PeriodicPassDriver(
        _pass(store, renewer, FixedClock(_NOW)).run,
        name="test-credential-renewal",
        label="credential renewal pass",
        log=get_logger("tests.credential_renewal"),
        interval=lambda: 60,
        jitter_seconds=0,
        stop_timeout_seconds=0.2,
        clock=SystemMonotonicClock(),
    )
    ctx = make_context(
        store,
        hub=FakeHub(),
        provider=FakeProvider({}),
        harness=FakeHarness(handle=WorkerHandle(session_id="s", pid=1, process_start_time="t", pgid=1), verdict="pass"),
        probe=FakeProbe(),
        clock=FixedClock(_NOW),
        config=LoopConfig(runner_name="r1", runner_id=FIXTURE_RUNNER_ID, bindings=serving(), agents=1),
    )
    driver.start()
    try:
        assert entered.wait(5)  # the renewal is now blocked inside the vendor call

        started = time.monotonic()
        tick(ctx)
        assert time.monotonic() - started < 5

        stop_started = time.monotonic()
        driver.stop()
        assert time.monotonic() - stop_started < 2
    finally:
        release.set()
        # driver.stop() abandons a thread still blocked in the vendor call; wait for it to finish so the
        # store connection it holds is closed before the open-file scan runs.
        driver.thread.join(10)
        assert not driver.thread.is_alive()


def test_a_renewal_outcome_refuses_unrecorded_at_construction() -> None:
    with pytest.raises(ValueError, match="UNRECORDED"):
        RenewalOutcome(RenewalResult.UNRECORDED)
