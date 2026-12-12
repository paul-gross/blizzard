"""Durable intent to unwind an active lease whose local binding mismatches its route."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from blizzard.foundation.roles import domain_model


class IRecoveryUnit(Protocol):
    """Opaque open lease or takeover transaction, validated by the store."""


@domain_model
@dataclass(frozen=True)
class BindingRecovery:
    """The route and exact local binding rows observed before starting recovery."""

    chunk_id: str
    lease_id: str
    route_id: str
    epoch: int
    workspace_id: str
    environment_ids: tuple[str, ...]
    binding_ids: tuple[int, ...]
    attempt_id: str = ""


@domain_model
@dataclass(frozen=True)
class BindingRelease:
    """A route and local binding tenure to release without an active lease."""

    chunk_id: str
    route_id: str
    epoch: int
    workspace_id: str
    environment_ids: tuple[str, ...]
    binding_ids: tuple[int, ...]
    kind: Literal["throttled", "incomplete-binding"]
    attempt_id: str = ""


class IReadBindingRecoveryRepository(Protocol):
    def pending_intent_chunks(self) -> set[str]: ...

    def quarantined_chunks(self) -> set[str]: ...

    def pending_binding_recoveries(self) -> list[BindingRecovery]:
        """Read pending recovery intents for this runner."""
        ...

    def pending_binding_releases(self) -> list[BindingRelease]: ...


class IWriteBindingRecoveryRepository(IReadBindingRecoveryRepository, Protocol):
    def record_binding_release(
        self, release: BindingRelease, *, recorded_at: datetime, unit: IRecoveryUnit
    ) -> bool: ...

    def complete_binding_release(
        self,
        *,
        chunk_id: str,
        route_id: str,
        epoch: int,
        completed_at: datetime,
        attempt_id: str = "",
        unit: IRecoveryUnit | None = None,
    ) -> None: ...
    def record_binding_recovery(
        self, recovery: BindingRecovery, *, recorded_at: datetime, unit: IRecoveryUnit | None = None
    ) -> None:
        """Record one complete intent atomically; a duplicate key is refused."""
        ...

    def complete_binding_recovery(
        self, *, chunk_id: str, lease_id: str, route_id: str, completed_at: datetime, attempt_id: str = ""
    ) -> None:
        """Record the intent's completion once. Terminal-chunk reconciliation must also close it."""
        ...


def pending_recovery_chunks(repository: IReadBindingRecoveryRepository) -> set[str]:
    return repository.quarantined_chunks() | repository.pending_intent_chunks()
