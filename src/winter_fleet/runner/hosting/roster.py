"""The host's runners as one read of its store saw them — the values the stopped-host verbs decide on."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.hosting.model import HostedRoster, HostedRunner, hosted_beside_the_file
from winter_fleet.runner.hosting.names import RecordedName, hosted_name
from winter_fleet.runner.hosting.ports import IReadHostedRunnerRepository, IReadRunnerNames


@domain_model
@dataclass(frozen=True)
class HostRoster:
    """What a host's store says of its runners, read once: the ids its identity rows ``named`` (oldest first), every
    runner it ``hosted`` (added or retired), the ``active``/``retired`` split, each runner's stored ``names`` by id,
    and the ids hosted ``beside_the_file`` — by a route, the page, an apply or a stopped host's ``runner add``."""

    named: tuple[str, ...] = ()
    hosted: frozenset[str] = frozenset()
    split: HostedRoster = field(default_factory=HostedRoster)
    names: Mapping[str, str] = field(default_factory=lambda: dict[str, str]())
    beside_the_file: frozenset[str] = frozenset()

    @property
    def active(self) -> tuple[str, ...]:
        """The runners no fact retires, in the order they were first hosted."""
        return self.split.active

    @property
    def retired(self) -> frozenset[str]:
        """The runners a ``retired`` fact names."""
        return self.split.retired

    def name_of(self, runner_id: str) -> str:
        """``runner_id``'s stored name, else its id."""
        return self.names.get(runner_id, runner_id)

    def through_a_door(self) -> frozenset[str]:
        """The ids of the runners the store hosts through a store door — retired, or hosted beside the host file — none
        of which a ``[[runner]]`` being joined can be."""
        return frozenset(runner_id for runner_id in self.hosted if self._through_a_door(runner_id))

    def named_beside(self, siblings: Collection[str]) -> str | None:
        """The oldest named runner not claimed by a sibling or hosted through a store door."""
        taken = self.through_a_door() | frozenset(siblings)
        return next((runner_id for runner_id in self.named if runner_id not in taken), None)

    def _through_a_door(self, runner_id: str) -> bool:
        return runner_id in self.retired or runner_id in self.beside_the_file


def beside_the_file_of(hosted: tuple[HostedRunner, ...]) -> frozenset[str]:
    """The ids among ``hosted`` whose facts say they were hosted other than by the host file's seed or a join."""
    return frozenset(runner.runner_id for runner in hosted if hosted_beside_the_file(runner.facts))


class IReadHostRoster(Protocol):
    """The host's runners, read afresh at each call."""

    def read(self) -> HostRoster:
        """The roster as the store holds it now; a store error propagates."""
        ...


@dataclass(frozen=True)
class HostRosterReader:
    """The host's roster over its hosted-runner and runner-name reads, a fresh :class:`HostRoster` at each read, since
    a seed moves hosted rows between reads."""

    hosted: IReadHostedRunnerRepository
    names: IReadRunnerNames

    def read(self) -> HostRoster:
        recorded = self.names.recorded_names()
        return HostRoster(
            named=self.names.named_runners(),
            hosted=self.hosted.hosted_runner_ids(),
            split=self.hosted.roster(),
            names={runner_id: recorded_name(recorded, runner_id) for runner_id in recorded},
            beside_the_file=beside_the_file_of(self.hosted.all_hosted()),
        )


def recorded_name(recorded: Mapping[str, RecordedName], runner_id: str) -> str:
    """:func:`~winter_fleet.runner.hosting.names.hosted_name` of what ``recorded`` holds of ``runner_id``."""
    name = recorded.get(runner_id, RecordedName())
    return hosted_name(name.stored, name.identity_name, runner_id)


_roster_reader_conforms: type[IReadHostRoster] = HostRosterReader
