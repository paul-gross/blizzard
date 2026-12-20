"""A restarted runner never owns the original supervisor's control writer."""

from pathlib import Path
from typing import Protocol

from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.runner.leases.model import Lease, ShellAttempt
from winter_fleet.runner.lifecycle.attempt import Attempt, AttemptContext


class ShellRecoveryContext(AttemptContext, Protocol): ...


def recovery_owns(ctx: ShellRecoveryContext, lease: Lease, journal: ShellAttempt, *, retry: bool) -> bool:
    """Wait for EOF cleanup, then either retry an interrupted attempt or hold an unsafe binding."""
    worker = ctx.shell_runs.active.get(lease.lease_id)
    if worker is not None:
        if not worker.done.is_set() or not worker.unproven:
            return False
        del ctx.shell_runs.active[lease.lease_id]
        Attempt(ctx, lease, journal=journal).quarantine_shell()
        return True
    supervisor = journal.supervisor
    cleanup = "unproven"
    if supervisor is not None:
        try:
            scratch = ctx.worker_scratch.path(lease.lease_id)
            if scratch:
                cleanup = ctx.shell_runs.supervision.cleanup(
                    supervisor.supervisor_pid,
                    supervisor.boot_id,
                    supervisor.start_ticks,
                    Path(scratch) / f"shell-clean-{supervisor.incarnation}",
                )
        except OSError:
            cleanup = "unproven"
    if cleanup == "running":
        return True
    attempt = Attempt(ctx, lease, journal=journal)
    if cleanup != "clean":
        attempt.quarantine_shell()
        return True
    if not retry:
        return False
    attempt.reject_shell(reason=LeaseClosureReason.REAPED, via="shell interrupted before submission")
    return True
