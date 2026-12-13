"""Runner decision locks in acquisition order."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from blizzard.foundation.host_record_kind import RecordKind
from blizzard.foundation.roles import domain_model


class RunnerLock(StrEnum):
    """Declaration order is acquisition rank."""

    HOSTING = "hosting"
    HOST_SETTINGS = "host_settings"
    HOST_RECORDS = "host_records"
    RUNNER = "runner"


_RANK = {namespace: rank for rank, namespace in enumerate(RunnerLock)}


@domain_model
@dataclass(frozen=True)
class RunnerLockKey:
    """One resource, with an empty key for a host-wide singleton."""

    namespace: RunnerLock
    key: str

    def __lt__(self, other: RunnerLockKey) -> bool:
        return (_RANK[self.namespace], self.key) < (_RANK[other.namespace], other.key)


def hosting_lock() -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOSTING, "")


def host_settings_lock() -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOST_SETTINGS, "")


def host_records_lock(kind: RecordKind) -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.HOST_RECORDS, kind.value)


def runner_lock(runner_id: str) -> RunnerLockKey:
    return RunnerLockKey(RunnerLock.RUNNER, runner_id)


class IHostLocks(Protocol):
    """The host member used by store openers on their own connection."""

    def lock_keys(self, conn: object, keys: Sequence[RunnerLockKey]) -> None: ...
