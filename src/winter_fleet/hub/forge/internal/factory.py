"""Builds a repository's forge adapter by its forge's kind, and the per-tenant registry handing out its roles.

A ``kind -> adapter`` map selects the adapter; confined to ``internal/`` (``bzh:dependency-inversion``), so no adapter
class is imported outside here and the composition roots, and ``httpx2`` stays out of the seam."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import httpx2

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.forges import FORGE_KIND_CAPABILITIES, IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.config.secrets import ISecretReader
from winter_fleet.hub.forge.auth import IForgeAuthorizations
from winter_fleet.hub.forge.budget import ForgeBudgets
from winter_fleet.hub.forge.internal.authorizations import ForgeAuthorizations
from winter_fleet.hub.forge.internal.github_auth import InstallationTokens
from winter_fleet.hub.forge.internal.github_landing import GitHubLanding
from winter_fleet.hub.forge.internal.github_readiness import GitHubReadinessProbe
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.forge.readiness import ICredentialProbe
from winter_fleet.hub.forge.registry import ForgeBinding, ForgeRegistry, IForgeAdapter, WriteLocks
from winter_fleet.hub.live_config import ConfigObjectCache


def build_forge_adapter(
    binding: ForgeBinding,
    *,
    clock: IClock,
    instrument: Callable[[httpx2.AsyncClient], None] | None = None,
) -> IForgeAdapter:
    """The adapter ``binding``'s forge kind names; an unknown kind fails at config load, so it cannot reach here."""
    kinds = {"github": GitHubLanding}
    return kinds[binding.kind](binding, clock=clock, instrument=instrument)


def build_credential_probes() -> Mapping[str, ICredentialProbe]:
    """Each forge kind's read-only credential check, by kind."""
    return {"github": GitHubReadinessProbe()}


def build_installation_tokens(clock: IClock) -> InstallationTokens:
    """A tenant's installation tokens, renewed on its clock — held for the tenant's life, so an adapter rebuilt by an
    edit keeps the token its predecessor minted."""
    return InstallationTokens(clock=clock)


def build_forge_authorizations(
    secrets: ISecretReader, *, forges: IReadForgeRepository, tokens: InstallationTokens
) -> IForgeAuthorizations:
    """A tenant's forge authorization boundary over its secret reader — the reader's one forge holder — minting
    through its installation ``tokens`` against the forges ``forges`` names."""
    return ForgeAuthorizations(secrets=secrets, forges=forges, tokens=tokens)


def build_forge_registry(
    *,
    records: IReadRepositoryRecordRepository,
    forges: IReadForgeRepository,
    credentials: IReadCredentialRepository,
    objects: ConfigObjectCache,
    authorizations: IForgeAuthorizations,
    clock: IClock,
    budgets: ForgeBudgets,
    write_locks: WriteLocks,
    capabilities: Mapping[str, frozenset[Capability]] = FORGE_KIND_CAPABILITIES,
    instrument: Callable[[httpx2.AsyncClient], None] | None = None,
) -> ForgeRegistry:
    """A tenant's registry over its repository, forge and credential records, cache, authorization boundary, and rate
    budgets."""
    return ForgeRegistry(
        records=records,
        forges=forges,
        credentials=credentials,
        objects=objects,
        authorizations=authorizations,
        build=lambda binding: build_forge_adapter(binding, clock=clock, instrument=instrument),
        capabilities=capabilities,
        budgets=budgets,
        write_locks=write_locks,
        dialects=rate_dialect,
    )
