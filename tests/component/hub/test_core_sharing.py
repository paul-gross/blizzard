"""A hub process's tenant and process scopes hold the very instances every service and the work-source registry
share (component tier) — identity, not equality, so no second copy hides behind an equal-looking one."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import add_tenant, build_hub, configured_core, default_tenant, tenant_adapter_of
from tests.support.transition_identity import (
    port_identity_violations,
    process_identity_violations,
    process_sharing_violations,
)
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.auth.internal.user_repository import UserRepository
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.execution.claim import ClaimService
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.garden.findings.bucket import FindingBucketReader
from winter_fleet.hub.domain.garden.findings.model import IReadFindingRepository, IWriteFindingRepository
from winter_fleet.hub.domain.garden.proposals.closure import GardenProposalClosureService
from winter_fleet.hub.domain.observability.hub_events import IReadHubEventLog
from winter_fleet.hub.domain.operations.delete import DeleteService
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.urgency.ports import IReadUrgencyRepository, IWriteUrgencyRepository
from winter_fleet.hub.domain.urgency.services import TenantDefault, UrgencyLifecycle, UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.forge.auth import ForgeScope, IForgeAuthorizations, ScopedAuthorizations
from winter_fleet.hub.forge.budget import ForgeBudgets
from winter_fleet.hub.forge.refusals import refusal_reader
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreError
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.hub_event_log_store import HubEventLogStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyStore
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import HubTransactions
from winter_fleet.hub.tenancy import StoreScope, TenantId
from winter_fleet.hub.work_sources.authorizations import IWorkSourceAuthorizations
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.hub_work_source import HubWorkSource
from winter_fleet.hub.work_sources.rate_gate import IWorkSourceRateBudgets
from winter_fleet.hub.work_sources.refusal_reader import IWorkSourceRefusalReaders


@dataclass(frozen=True)
class _Planted:
    """A scope's resolver answering ``key`` with ``planted`` — a second copy the identity gates must name."""

    inner: Resolver
    key: Any
    planted: object

    def get(self, dependency_type: Any, component: str | None = "") -> Any:
        if dependency_type is self.key:
            return self.planted
        return self.inner.get(dependency_type, component)


def test_the_tenants_services_share_its_stores(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    assert hub.default_adapter(DeleteService) is hub.default_adapter(GardenProposalClosureService).items.delete
    assert hub.default_adapter(IReadRunnerRegistry) is hub.default_adapter(ClaimService).registry
    assert hub.default_adapter(IReadRunnerRegistry) is hub.default_adapter(FleetService).registry


def test_the_work_source_ports_are_bound_over_the_tenants_forge_seams(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    authorizations = hub.default_adapter(IWorkSourceAuthorizations)

    assert hub.default_adapter(IWorkSourceRateBudgets) is hub.default_adapter(ForgeBudgets)
    assert isinstance(authorizations, ScopedAuthorizations)
    assert authorizations.scope is ForgeScope.WORK_SOURCE
    assert authorizations.authorizations is hub.default_adapter(IForgeAuthorizations)
    assert hub.default_adapter(IWorkSourceRefusalReaders) is refusal_reader


def test_the_garden_proposal_closure_and_the_hub_source_share_one_edit_service(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    hub_editor = hub.work_sources.editor("hub")
    assert hub_editor is not None

    assert isinstance(hub_editor, HubWorkSource)
    assert hub_editor._edits is hub.default_adapter(GardenProposalClosureService).items  # pyright: ignore[reportPrivateUsage]  # the shared instance is wiring, observable only on the private seam


def test_the_harness_reads_the_default_tenants_scope(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None

    assert tenant_adapter_of(hub.app, IReadRunnerRegistry) is hub.default_adapter(IReadRunnerRegistry)
    assert hub.app.state.hub_process is hub.process
    assert hub.events is hub.default_adapter(EventBroker)
    assert hub.default_adapter(IReadUserRepository) is hub.resolve_hub(UserRepository)


def test_a_second_tenant_gets_its_own_services_and_leaves_the_default_one_named(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tenant = default_tenant(hub.engine)
    registry = hub.default_adapter(IReadRunnerRegistry)

    second = add_tenant(hub.engine, "second")

    assert hub.resolve(second, IReadRunnerRegistry) is not registry
    assert hub.resolve(second, EventBroker) is not hub.default_adapter(EventBroker)
    assert hub.resolve(tenant, IReadRunnerRegistry) is registry
    assert hub.client.get("/api/chunks").status_code == 200


def test_the_stores_a_process_opens_for_a_tenant_are_scoped_to_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    scope = StoreScope(default_tenant(hub.engine))

    process = configured_core(hub.engine, tmp_path, clock=hub.clock)

    assert process.tenants.resolve(scope, ScopedConnections).scope == scope


def test_transaction_binding_is_shared_only_within_one_tenant(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    process = configured_core(hub.engine, tmp_path, clock=hub.clock)
    first = process.tenants.open(StoreScope(default_tenant(hub.engine))).resolver
    second = process.tenants.open(StoreScope(add_tenant(hub.engine, "other"))).resolver

    assert first.get(DeleteService)._transactions is first.get(HubTransactions)  # pyright: ignore[reportPrivateUsage]  # the shared binding is wiring, observable only on the private seam
    assert second.get(HubTransactions) is not first.get(HubTransactions)


def test_the_process_reads_no_tenant_until_one_is_opened_so_a_stale_store_still_builds(tmp_path: Path) -> None:
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'empty.db'}")

    process = configured_core(engine, tmp_path, clock=SystemClock())

    with pytest.raises(HubStoreError):
        process.tenants.open(StoreScope(TenantId("ten_01J0000000000000000000000")))


def test_every_port_is_its_adapters_instance(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    tenant = hub.process.tenants.open(StoreScope(default_tenant(hub.engine))).resolver

    assert port_identity_violations(tenant) == []


def test_the_port_identity_gate_fails_a_planted_second_copy(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tenant = hub.process.tenants.open(StoreScope(default_tenant(hub.engine))).resolver

    planted = _Planted(tenant, IReadFindingRepository, FindingStore(tenant.get(ScopedConnections)))

    assert port_identity_violations(planted) == ["IReadFindingRepository is not FindingStore's instance"]


def test_a_background_resolution_and_a_request_share_one_finding_store(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tenant = default_tenant(hub.engine)
    findings = hub.default_adapter(IReadFindingRepository)

    writes = hub.process.tenants.resolve(StoreScope(tenant), IWriteFindingRepository)
    every = dict(hub.process.tenants.every_open(IReadFindingRepository))

    assert hub.default_adapter(FindingBucketReader).findings is findings
    assert every[tenant] is findings
    assert writes is findings
    assert hub.resolve(add_tenant(hub.engine, "other"), IReadFindingRepository) is not findings


def test_every_process_port_is_its_container_instance(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    assert process_identity_violations(hub.process.resolver) == []


def test_the_process_identity_gate_fails_a_planted_second_copy(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    process = hub.process.resolver

    planted = _Planted(process, IReadHubEventLog, HubEventLogStore(process.get(HubStoreConnections)))

    assert process_identity_violations(planted) == ["IReadHubEventLog is not its container instance"]


def test_every_tenant_resolves_the_process_actions_codec_and_packaged_loaders(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    second = add_tenant(hub.engine, "second")

    for tenant in (default_tenant(hub.engine), second):
        scope = hub.process.tenants.open(StoreScope(tenant)).resolver
        assert process_sharing_violations(hub.process.resolver, scope) == []


def test_the_urgency_ports_and_services_are_one_instance_within_a_tenant_and_apart_across_two(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    first = default_tenant(hub.engine)
    second = add_tenant(hub.engine, "second")

    adapter = hub.resolve(first, UrgencyStore)
    assert hub.resolve(first, IReadUrgencyRepository) is adapter
    assert hub.resolve(first, IWriteUrgencyRepository) is adapter
    for key in (UrgencyStore, UrgencyReading, TenantDefault, UrgencyLifecycle):
        assert hub.resolve(second, key) is not hub.resolve(first, key)


def test_a_tenants_work_source_client_is_its_own_and_closes_once_when_the_tenant_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[WorkSourceClient] = []
    close = WorkSourceClient.close

    def counting_close(client: WorkSourceClient) -> None:
        closed.append(client)
        close(client)

    monkeypatch.setattr(WorkSourceClient, "close", counting_close)
    hub = build_hub(tmp_path)
    process = configured_core(hub.engine, tmp_path, clock=hub.clock)
    first = StoreScope(default_tenant(hub.engine))
    second = StoreScope(add_tenant(hub.engine, "second"))
    kept = process.tenants.resolve(first, WorkSourceClient)
    evicted = process.tenants.resolve(second, WorkSourceClient)
    assert process.tenants.resolve(first, WorkSourceClient) is kept
    assert evicted is not kept

    process.tenants.evict(second.tenant)

    assert closed == [evicted]
    assert not kept.is_closed
    process.tenants.close()
    assert closed == [evicted, kept]
