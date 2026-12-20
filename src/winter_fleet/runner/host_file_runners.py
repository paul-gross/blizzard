"""The host file's runners as the store comes to host them, and the entries of the runners it hosts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.runner.host_config import HostConfig, RunnerEntry
from winter_fleet.runner.hosting.model import SEED, HostingFact
from winter_fleet.runner.hosting.ports import (
    IReadHostedRunnerRepository,
    IReadRunnerNames,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hosting.roster import recorded_name
from winter_fleet.runner.transactions import IHostTransactions, hosting_lock


@dataclass(frozen=True)
class HostFileRunners:
    """Hosts the host file's runners, as a start does once the store is judged the host's."""

    config: HostConfig
    hosted: IWriteHostedRunnerRepository
    transactions: IHostTransactions
    clock: IClock

    def host(self, warn: Callable[[str], None]) -> None:
        """Every ``[[runner]]`` with an id the store neither hosts nor holds retired gets its hosted row and ``added``
        fact, all in one unit under the hosting lock, so no crash leaves a hosting store with an identity row and no
        hosted row. A scaffold is hosted by its join. An entry naming a runner the store holds retired is never
        started, and ``warn`` receives a line for it."""
        hosting = HostingFact(actor=SEED, door=SEED, at=self.clock.now())
        with self.transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[hosting_lock()])
            retired = self.hosted.retired(transaction=locked)
            self.hosted.host(
                [entry.id for entry in self.config.runners if entry.id is not None and entry.id not in retired],
                hosting,
                alongside=(),
                transaction=locked,
            )
        for entry in self.config.runners:
            if entry.id is not None and entry.id in retired:
                warn(
                    f"warning: runner {entry.name} ({entry.id}) is retired; its `[[runner]]` is no longer read — "
                    "remove it"
                )


@dataclass(frozen=True)
class HostedEntries:
    """The entries of the runners the store hosts and has not retired."""

    config: HostConfig
    hosted: IReadHostedRunnerRepository
    names: IReadRunnerNames

    def active(self) -> list[RunnerEntry]:
        """The ``[[runner]]`` naming each active hosted runner, in file order, then an entry for each the file does not
        name, in the order it was hosted, built from its stored ``name``. Every runner's binding is made from the
        hosted runners, never from the file's ``id``."""
        active = self.hosted.active()
        named = {entry.id: entry for entry in self.config.runners if entry.id is not None}
        entries = [named[runner_id] for runner_id in named if runner_id in active]
        unnamed = [runner_id for runner_id in active if runner_id not in named]
        recorded = self.names.recorded_names() if unnamed else {}
        entries.extend(self.config.hosted_entry(runner_id, recorded_name(recorded, runner_id)) for runner_id in unnamed)
        return entries
