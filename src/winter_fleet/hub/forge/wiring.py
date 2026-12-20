"""The forge area's registrations: the process's per-kind credential checks, and each tenant's forge seams.

Budgets and installation tokens are held per tenant beside the adapter cache, so a rebuilt adapter keeps the budget it
spends and the token its predecessor minted. The work-source family's own ports bind onto these same instances. The
store-free graph declares each tenant registration absent, from the same roster."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.platform_tracing.handle import IInstrumentClient
from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.forges import DEFAULT_RATE_RESERVE, ForgeId, IReadForgeRepository, RateReserve
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository
from winter_fleet.hub.domain.config.secrets import ISecretReader
from winter_fleet.hub.domain.config.work_sources import IReadWorkSourceRepository
from winter_fleet.hub.domain.garden.delivery.validation import IProjectCommitResolvers
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.forge.auth import ForgeScope, IForgeAuthorizations, ScopedAuthorizations
from winter_fleet.hub.forge.budget import ForgeBudgets
from winter_fleet.hub.forge.budget_notices import BudgetNoticeDrain
from winter_fleet.hub.forge.commit_check import COMMIT_CHECK_SECONDS, SeamCommitResolver
from winter_fleet.hub.forge.commit_links import LandedCommitLinks
from winter_fleet.hub.forge.internal.factory import (
    build_credential_probes,
    build_forge_authorizations,
    build_forge_registry,
    build_installation_tokens,
)
from winter_fleet.hub.forge.internal.github_auth import InstallationTokens
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.forge.readiness import CheckBudget, CredentialReadiness, ICredentialProbe
from winter_fleet.hub.forge.refusals import refusal_reader
from winter_fleet.hub.forge.registry import ForgeRegistry, WriteLocks
from winter_fleet.hub.live_config import ConfigObjectCache
from winter_fleet.hub.tenancy import STORE_UNAVAILABLE
from winter_fleet.hub.work_sources.authorizations import IWorkSourceAuthorizations
from winter_fleet.hub.work_sources.rate_gate import IWorkSourceRateBudgets
from winter_fleet.hub.work_sources.refusal_reader import IWorkSourceRefusalReaders


def register_process(registry: Registry) -> None:
    """Declare the credential probes, by forge kind."""
    registry.factory(build_credential_probes, lifetime=Lifetime.PROCESS)


def forge_authorizations(
    secrets: ISecretReader, forges: IReadForgeRepository, tokens: InstallationTokens
) -> IForgeAuthorizations:
    """The tenant's authorization boundary, the one holder of its secret reader."""
    return build_forge_authorizations(secrets, forges=forges, tokens=tokens)


def forge_budgets(clock: IClock, forges: IReadForgeRepository) -> ForgeBudgets:
    """The tenant's rate budgets, one per forge key, read in each forge kind's rate dialect and admitted against its
    forge's reserve as the store holds it at that admit (``bzh:config-read-on-use``)."""

    def reserve_for(forge_id: str) -> RateReserve:
        forge = forges.get(ForgeId(forge_id))
        return DEFAULT_RATE_RESERVE if forge is None else forge.fields.rate_reserve

    return ForgeBudgets(clock=clock, dialects=rate_dialect, reserve_for=reserve_for)


def work_source_authorizations(authorizations: IForgeAuthorizations) -> IWorkSourceAuthorizations:
    """The tenant's authorization boundary, fixed to work-source use."""
    return ScopedAuthorizations(authorizations, ForgeScope.WORK_SOURCE)


def work_source_refusal_readers() -> IWorkSourceRefusalReaders:
    """The forge kinds' refusal readers, as the work-source family selects them."""
    return refusal_reader


def forge_registry(
    records: IReadRepositoryRecordRepository,
    forges: IReadForgeRepository,
    credentials: IReadCredentialRepository,
    objects: ConfigObjectCache,
    authorizations: IForgeAuthorizations,
    clock: IClock,
    budgets: ForgeBudgets,
    write_locks: WriteLocks,
    instrument: IInstrumentClient,
) -> ForgeRegistry:
    """The tenant's forge registry with every forge kind's adapter, each cached by its records' revisions."""
    return build_forge_registry(
        records=records,
        forges=forges,
        credentials=credentials,
        objects=objects,
        authorizations=authorizations,
        clock=clock,
        budgets=budgets,
        write_locks=write_locks,
        instrument=instrument,
    )


def commit_resolver(
    repositories: IReadRepositoryRecordRepository,
    forge_records: IReadForgeRepository,
    links: IReadProjectLinks,
    forges: ForgeRegistry,
    loop: ActionLoop,
) -> SeamCommitResolver:
    """A project's resolver of a cited commit, run on the action loop and waited on for the default bound."""
    return SeamCommitResolver(
        repositories=repositories,
        forge_records=forge_records,
        links=links,
        forges=forges,
        loop=loop,
        timeout=COMMIT_CHECK_SECONDS,
    )


def credential_readiness(
    repositories: IReadRepositoryRecordRepository,
    work_sources: IReadWorkSourceRepository,
    forges: IReadForgeRepository,
    authorizations: IForgeAuthorizations,
    budgets: ForgeBudgets,
    probes: Mapping[str, ICredentialProbe],
    event_log: EventLogService,
    clock: IClock,
    monotonic: IMonotonicClock,
) -> CredentialReadiness:
    """The tenant's read-only credential check, within the default check budget."""
    return CredentialReadiness(
        repositories=repositories,
        work_sources=work_sources,
        forges=forges,
        authorizations=authorizations,
        budgets=budgets,
        probes=probes,
        event_log=event_log,
        clock=clock,
        monotonic=monotonic,
        budget=CheckBudget(),
    )


def register_tenant(registry: Registry) -> None:
    """Declare the tenant's forge seams, the work-source family's ports over them, the landed-commit read port over the
    one links instance, and the drain of the budgets' notices into the event log."""
    registry.factory(build_installation_tokens, lifetime=Lifetime.TENANT)
    registry.factory(forge_authorizations, lifetime=Lifetime.TENANT)
    budgets = registry.factory(forge_budgets, lifetime=Lifetime.TENANT)
    registry.alias(port(IWorkSourceRateBudgets), budgets)
    registry.factory(work_source_authorizations, lifetime=Lifetime.TENANT)
    registry.factory(work_source_refusal_readers, lifetime=Lifetime.TENANT)
    registry.service(WriteLocks, lifetime=Lifetime.TENANT)
    registry.factory(forge_registry, lifetime=Lifetime.TENANT)
    resolver = registry.factory(commit_resolver, lifetime=Lifetime.TENANT)
    registry.alias(port(IProjectCommitResolvers), resolver)
    links = registry.service(LandedCommitLinks, lifetime=Lifetime.TENANT)
    registry.alias(port(ILandedCommitLinks), links)
    registry.factory(credential_readiness, lifetime=Lifetime.TENANT)
    registry.service(BudgetNoticeDrain, lifetime=Lifetime.TENANT)


#: Every key :func:`register_tenant` declares, for the store-free graph to declare absent.
_TENANT_KEYS: tuple[type[Any], ...] = (
    InstallationTokens,
    IForgeAuthorizations,
    ForgeBudgets,
    IWorkSourceRateBudgets,
    IWorkSourceAuthorizations,
    IWorkSourceRefusalReaders,
    WriteLocks,
    ForgeRegistry,
    SeamCommitResolver,
    IProjectCommitResolvers,
    LandedCommitLinks,
    ILandedCommitLinks,
    CredentialReadiness,
    BudgetNoticeDrain,
)


def register_tenant_absent(registry: Registry) -> None:
    """Declare the tenant's forge seams absent, for the store-free graph."""
    for missing in _TENANT_KEYS:
        registry.absent(port(missing), lifetime=Lifetime.TENANT, label=STORE_UNAVAILABLE)
