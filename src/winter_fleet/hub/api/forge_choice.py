"""What a repository or work-source write states of its forge, as the domain reads it (``bzh:domain-takes-objects``)."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.hub.domain.config.forge_resolution import FORGE_FIELD, ForgeChoice, MovedField
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType


class _NamesForge(Protocol):
    @property
    def forge(self) -> str | None: ...

    @property
    def model_fields_set(self) -> set[str]: ...

    @property
    def moved(self) -> tuple[tuple[str, object], ...]: ...


def forge_choice(request: _NamesForge, forges: IReadForgeRepository) -> ForgeChoice:
    """``request``'s ``forge`` with the forge it resolves to, and every address field it sent."""
    forge: str | UnsetType = UNSET
    if FORGE_FIELD in request.model_fields_set:
        forge = ForgeChoice.named_forge(request.forge)
    return ForgeChoice(
        forge=forge,
        named=None if forge is UNSET else forges.resolve(forge),
        moved=tuple(MovedField(name, value if isinstance(value, str) else None) for name, value in request.moved),
    )
