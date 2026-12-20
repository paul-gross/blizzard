"""A joined runner written to the host's store: its identity row, its hosting and an added runner's sealed token, in
one unit under the hosting lock and the joined runner's lock."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.runner.hosting.model import HostingFact
from winter_fleet.runner.hosting.ports import (
    IAdmittedRunners,
    IReadRunnerNames,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.transactions import IHostTransactions, hosting_lock, runner_lock

_log = get_logger("winter_fleet.runner.hosting")


@dataclass(frozen=True)
class RunnerJoin:
    """Records a runner the hub joined under the host."""

    transactions: IHostTransactions
    admitted: IAdmittedRunners
    hosted: IWriteHostedRunnerRepository
    stored_names: IReadRunnerNames
    hub_tokens: IWriteAdmittedHubToken

    def record(self, identity: RunnerIdentity, hosting: HostingFact, token: SealedValue | None = None) -> bool:
        """Write ``identity``'s row and, unless the store already holds the runner, its hosted row and ``added`` fact,
        with ``token`` as its sealed hub token's first row unless it holds one, so no crash leaves the row unhosted. A
        store hosting no runner yet first hosts every runner its identity rows name. Whether the runner was hosted
        now."""
        runner_id = identity.runner_id
        admitted = self.admitted.of(runner_id)
        with self.transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[hosting_lock(), runner_lock(runner_id)])
            named = self.stored_names.named_runners(transaction=locked)
            admitted.identity.record_runner_identity(identity, transaction=locked)
            hosted = bool(self.hosted.host([runner_id], hosting, alongside=named, transaction=locked))
            if token is not None:
                self.hub_tokens.seal_if_absent(runner_id, token, at=hosting.at, transaction=locked)
        _log.info("joined runner recorded", runner_id=runner_id, hosted=hosted, door=hosting.door)
        return hosted
