"""A shell supervisor's start time is stored whole on every backend, however long its host has been up."""

from datetime import UTC, datetime

from tests.support.migrations.store_backends import RunnerHost
from tests.support.runner_fakes import FIXTURE_RUNNER_ID, SqlAlchemyRunnerStore, runner_store_errors
from tests.support.shell_fixture import admit_shell
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.leases.model import NewLease, NewMint, ShellSupervisor


def test_start_ticks_past_32_bits_round_trip(runner_host: RunnerHost) -> None:
    engine = create_engine_from_url(runner_host().db_url)
    try:
        store = SqlAlchemyRunnerStore(engine, runner_store_errors(), FIXTURE_RUNNER_ID)
        at = datetime(2026, 12, 12, tzinfo=UTC)
        lease = NewLease("lease_1", "ch_1", "graph", "node", "Checks", 1, 0, at)
        seq = store.record_mint(NewMint(lease, None, LEASE_MINTED, "{}", shell=True, shell_route_id="route"))
        admit_shell(store, store, store, seq, "lease_1", at=at)

        store.record_shell_running(
            "lease_1", supervisor_pid=1, boot_id="boot", start_ticks=2**31, incarnation="proof", at=at
        )

        supervisor = store.shell_attempts(["lease_1"])["lease_1"].supervisor
        assert supervisor == ShellSupervisor(1, "boot", 2**31, "proof")
    finally:
        engine.dispose()
