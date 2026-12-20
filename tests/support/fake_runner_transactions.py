"""An in-memory :class:`IRunnerTransactions` for a unit test whose domain caller opens its own unit: each unit's
declared keys recorded in the order the units opened, whether each is still open, and the token handed on opaque."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import cast

from winter_fleet.runner.transactions import IRunnerTransactions, LockedRunnerTransaction, RunnerLockKey


@dataclass
class FakeRunnerUnit:
    """One opened unit: the keys it declared, and whether its block is still running."""

    keys: list[RunnerLockKey] = field(default_factory=list[RunnerLockKey])
    open: bool = True

    def lock_set(self, *, keys: Sequence[RunnerLockKey] = (), leases: Sequence[str] = ()) -> LockedRunnerTransaction:
        self.keys = sorted(keys)
        return cast(LockedRunnerTransaction, self)

    @property
    def locked(self) -> bool:
        return True


@dataclass
class FakeRunnerTransactions:
    """Opens a fresh unit per :meth:`begin`; ``units`` holds each one in the order it opened."""

    units: list[FakeRunnerUnit] = field(default_factory=list[FakeRunnerUnit])
    #: The runner whose key a decision on these units declares.
    runner_id: str = "runner"

    @contextmanager
    def begin(self) -> Generator[FakeRunnerUnit]:
        unit = FakeRunnerUnit()
        self.units.append(unit)
        try:
            yield unit
        finally:
            unit.open = False

    @property
    def locked_keys(self) -> list[list[RunnerLockKey]]:
        return [unit.keys for unit in self.units]

    def as_port(self) -> IRunnerTransactions:
        return self
