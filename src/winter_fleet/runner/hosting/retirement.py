"""A retirement the running host notices at its hub, recorded as the runner's ``retired`` fact."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.hosting.model import HUB, HostingFact
from winter_fleet.runner.hosting.ports import IWriteHostedRunnerRepository
from winter_fleet.runner.hub.identity import HubRunnerBinding, IRecordRunnerRetired
from winter_fleet.runner.transactions import IHostTransactions, hosting_lock


class RetirementNotices:
    """Whether a retirement was recorded since the host tick last asked — so the tick drains it in the same pass."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._noticed = False

    def notice(self) -> None:
        with self._lock:
            self._noticed = True

    def take(self) -> bool:
        """Whether one was noticed since the last take; clears the notice."""
        with self._lock:
            noticed, self._noticed = self._noticed, False
        return noticed


@dataclass(frozen=True)
class HubNoticedRetirement:
    """Records ``runner_id``'s ``retired`` fact under the ``hub`` door and actor, stamped by ``clock``, in a unit under
    the hosting lock that re-reads the retired state, so it and an operator's retire append one fact between them. A
    runner the store does not host yet is hosted in the same unit, so its retirement has a row to belong to."""

    runner_id: str
    hosted: IWriteHostedRunnerRepository
    transactions: IHostTransactions
    clock: IClock
    notices: RetirementNotices

    def record_retired(self) -> bool:
        hosting = HostingFact(actor=HUB, door=HUB, at=self.clock.now())
        with self.transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[hosting_lock()])
            recorded = self.hosted.record_retired(self.runner_id, hosting, transaction=locked)
        if not recorded:
            return False
        self.notices.notice()
        return True


_record_runner_retired_conforms: type[IRecordRunnerRetired] = HubNoticedRetirement


def hub_noticed_retirement(
    binding: HubRunnerBinding,
    hosted: IWriteHostedRunnerRepository,
    transactions: IHostTransactions,
    clock: IClock,
    notices: RetirementNotices,
) -> HubNoticedRetirement:
    return HubNoticedRetirement(binding.runner_id, hosted, transactions, clock, notices)
