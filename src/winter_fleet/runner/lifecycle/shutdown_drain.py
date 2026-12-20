"""The graceful-shutdown worker drain — ``ResumeMarking.on_shutdown``'s step.

SIGINTs every marked lease's process group, waits at most its
``deadline_seconds`` in total (one shared budget, not one per worker), then SIGKILLs any survivor and orphans its
session, each orphan held to its harness's own bound. Makes no durable write: it only waits for
the worker's own envelope to reach the stdout file the next startup's usage recording reads back."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.process.owned_process import IOwnedProcessControl, interrupt_owned_process

_log = get_logger("winter_fleet.runner.loop")

#: How long a graceful shutdown, or a pause, waits for an interrupted worker before killing it.
DEFAULT_SHUTDOWN_DRAIN_SECONDS = 60.0

#: How often the drain re-polls the still-signalled groups between now and the deadline.
_POLL_INTERVAL_SECONDS = 0.5


@dataclass(frozen=True)
class ShutdownDrain:
    """SIGINTs, then waits out (bounded), every marked lease's process group."""

    process: IOwnedProcessControl
    clock: IClock
    sleep: Callable[[float], None]
    #: Called with each killed survivor's lease, so a turn that outlives its worker is stopped.
    orphan: Callable[[Lease], None]
    #: The drain's total time budget (``shutdown_drain_seconds``) — one shared deadline across every marked worker.
    deadline_seconds: float

    def run(self, leases: Sequence[Lease]) -> None:
        signalled: dict[int, Lease] = {}
        for lease in leases:
            if self._interrupt(lease):
                assert lease.pgid is not None  # `_interrupt` only signals a recorded group
                signalled[lease.pgid] = lease
        pgids = set(signalled)
        if not pgids:
            return
        deadline = self.clock.now().timestamp() + self.deadline_seconds
        exited: set[int] = set()
        while len(exited) < len(pgids) and self.clock.now().timestamp() < deadline:
            exited |= {pgid for pgid in pgids - exited if not self.process.group_alive(pgid)}
            if len(exited) < len(pgids):
                self.sleep(_POLL_INTERVAL_SECONDS)
        survivors = pgids - exited
        for pgid in survivors:
            self.process.kill_group(pgid)
            self.orphan(signalled[pgid])
        _log.info(
            "shutdown drain complete",
            signalled=len(pgids),
            exited_on_sigint=len(exited),
            killed=len(survivors),
        )

    def _interrupt(self, lease: Lease) -> bool:
        """The shared guarded interrupt over this lease's recorded group — ``False`` for a
        lease with nothing recorded to signal (no pgid, or an already-dead leader)."""
        return interrupt_owned_process(
            self.process, pid=lease.pid, process_start_time=lease.process_start_time, pgid=lease.pgid
        )
