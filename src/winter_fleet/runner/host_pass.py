"""The host's pass: its records and runner reconciles ahead of the host tick."""

from __future__ import annotations

from collections.abc import Callable

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.config import SubscriptionDeclaration
from winter_fleet.runner.host_records_live import HostRecordsReconcile
from winter_fleet.runner.host_settings_reader import HostSettingsInForce
from winter_fleet.runner.hosting.retirement import RetirementNotices
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.loop.step_passes import HostPassStepper


def host_pass_stepper(
    tick_in_force: HostTickInForce[SubscriptionDeclaration],
    *,
    clock: IClock,
    settings: HostSettingsInForce | None,
    records: HostRecordsReconcile | None,
    retirements: RetirementNotices,
    reconcile: Callable[[], None] | None = None,
) -> HostPassStepper:
    """The host's pass: the host record's snapshot and the reconcile of its workspaces and subscriptions with it, then
    ``reconcile`` of its live runners against its hosted ones, then the host tick — reconciling again right after
    the registration step whenever that step recorded a runner retired, so a hub-side retirement drains in the pass
    that notices it."""

    def after_report() -> None:
        if reconcile is not None and retirements.take():
            reconcile()

    def run() -> None:
        # The host record's snapshot first: its tool profile is in force for every tool child this pass launches.
        if settings is not None:
            effective = settings.take()
            taken = settings.taken
            # Then the host's workspaces and subscriptions, so this pass's report and every runner's next tick
            # read them as the records stand.
            if records is not None and taken is not None:
                records.run(effective, taken)
        if reconcile is not None:
            retirements.take()
            reconcile()
        tick_in_force.current().run(after_report)

    return HostPassStepper(run, clock=clock, log=get_logger("winter_fleet.runner.subscriptions"), label="host tick")
