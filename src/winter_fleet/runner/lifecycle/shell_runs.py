"""One runner's outstanding attempts, retained across ticks and settings refreshes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.process.check_supervisor import ICheckSupervision

if TYPE_CHECKING:
    from winter_fleet.runner.lifecycle.shell_worker import ShellWorker


@dataclass
class ShellRuns:
    supervision: ICheckSupervision
    active: dict[str, ShellWorker] = field(default_factory=dict[str, "ShellWorker"])

    def cancel(self, lease_id: str) -> bool:
        worker = self.active.get(lease_id)
        if worker is None:
            return True
        worker.stop()
        if not worker.done.is_set() or worker.unproven:
            return False
        del self.active[lease_id]
        return True


class ShellRunContext(Protocol):
    @property
    def shell_runs(self) -> ShellRuns: ...


def cancel_shell(ctx: ShellRunContext, lease: Lease) -> bool:
    """Revoke launch permission; callers must retain the binding until cleanup finishes."""
    return ctx.shell_runs.cancel(lease.lease_id)
