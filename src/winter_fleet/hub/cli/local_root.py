"""The hub local verbs' composition root: one store acquisition and one container per command, on the hub's lifetimes.

A verb picks its graph: :class:`StoreBacked` is the hub's store-backed ``PROCESS``/``TENANT`` translation with the
verb's areas beside it; :class:`SelectedArea` is the verb's areas alone, for one that reads a store another build still
serves. Either way the root lends the command's inputs, resolves only the declared collaborators, and closes the
container before disposing the store. It composes areas and registers nothing itself."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from winter_fleet.cli import command_root
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing
from winter_fleet.foundation.registry.interface import port
from winter_fleet.foundation.registry.internal.translation import HUB_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import ScopeValue, ScopeValues, supply
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.composition import open_hub_store
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.store.errors import HubStoreConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId

if TYPE_CHECKING:
    from winter_fleet.hub.cli.local_collaborators import HubLocalCollaborators
    from winter_fleet.hub.domain.observability.hub_events import HubEventLogService
    from winter_fleet.hub.process_root import HubProcess
    from winter_fleet.hub.runtime import StoredSettingKeys

#: Builds the values a store-backed graph's tenant accessor is supplied as, over the process read once it is open.
type TenantBinding = Callable[[Callable[[], HubProcess]], ScopeValue[Any]]


@dto
@dataclass(frozen=True)
class StoreBacked:
    """The hub's store-backed graph beside the verb's areas; ``tenants`` binds the verb's tenant accessor."""

    tenants: TenantBinding | None = None


@dto
@dataclass(frozen=True)
class SelectedArea:
    """The verb's own areas and nothing of the hub graph; the root lends them the store connections."""


type GraphShape = StoreBacked | SelectedArea


@contextmanager
def local_root(
    config: HubConfig,
    inputs: HubLocalCollaborators,
    *,
    graph: GraphShape,
    areas: Sequence[command_root.Area],
    values: Iterable[ScopeValue[Any]],
    owner: str,
    collaborators: Mapping[str, type[object]],
) -> Generator[dict[str, object]]:
    """Open ``config``'s store and one container over it; yield ``collaborators`` by name.

    The container closes when the block ends, then the engine is disposed, on success and on failure."""
    engine, connections = open_hub_store(config.db_url)
    try:
        match graph:
            case StoreBacked(tenants):
                opened = _store_backed(config, inputs, connections, areas, values, tenants)
            case SelectedArea():
                opened = _selected_area(connections, areas, values, owner)
        with opened as resolve:
            yield {name: resolve(wanted) for name, wanted in collaborators.items()}
    finally:
        engine.dispose()


@contextmanager
def _store_backed(
    config: HubConfig,
    inputs: HubLocalCollaborators,
    connections: HubStoreConnections,
    areas: Sequence[command_root.Area],
    values: Iterable[ScopeValue[Any]],
    tenants: TenantBinding | None,
) -> Generator[Callable[[type[object]], object]]:
    from winter_fleet.hub.delivery.action_registry import build_hub_actions
    from winter_fleet.hub.process_root import open_store_backed

    # The accessor is lent before the process exists and reads it only once a service calls through it.
    opened: list[HubProcess] = []
    lent = [*values, *([] if tenants is None else [tenants(lambda: opened[0])])]
    process = open_store_backed(
        connections,
        clock=inputs.clock,
        config=config,
        platform_tracing=DisabledPlatformTracing(),
        environ=inputs.environ,
        actions=build_hub_actions(inputs.environ),
        areas=areas,
        values=lent,
    )
    opened.append(process)
    with command_root.closing_after(lambda _failure: process.close()):
        yield process.resolver.get


@contextmanager
def _selected_area(
    connections: HubStoreConnections,
    areas: Sequence[command_root.Area],
    values: Iterable[ScopeValue[Any]],
    owner: str,
) -> Generator[Callable[[type[object]], object]]:
    container = build_container(
        command_root.registered(areas),
        HUB_LIFETIMES,
        owner=owner,
        values=ScopeValues((supply(port(HubStoreConnections), connections), *values)),
    )
    with command_root.closing_after(container.close):
        yield container.resolver.get


def import_tenants(process: Callable[[], HubProcess]) -> ScopeValue[Any]:
    """The legacy import's tenant accessor over ``process``'s open tenants and tenant scopes."""
    from winter_fleet.hub.cli.local_services import ImportTenants
    from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
    from winter_fleet.hub.open_tenants import OpenTenants
    from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
    from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
    from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
    from winter_fleet.hub.store.internal.project_store import ProjectStore
    from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
    from winter_fleet.hub.store.internal.secret_store import SecretStore
    from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore

    def of[T](wanted: type[T]) -> Callable[[TenantId], T]:
        return lambda tenant: process().tenants.resolve(StoreScope(tenant), wanted)

    return supply(
        port(ImportTenants),
        ImportTenants(
            open_tenants=lambda: process().resolver.get(OpenTenants).every(),
            authoring=of(ConfigAuthoring),
            imports=of(ConfigImportStore),
            secrets=of(SecretStore),
            work_sources=of(WorkSourceRecordStore),
            repositories=of(RepositoryRecordStore),
            forges=of(ForgeRecordStore),
            credentials=of(CredentialRecordStore),
            projects=of(ProjectStore),
        ),
    )


def rotation_tenants(process: Callable[[], HubProcess]) -> ScopeValue[Any]:
    """Key rotation's walk over every open tenant's secrets."""
    from winter_fleet.hub.cli.local_services import RotationTenants
    from winter_fleet.hub.store.internal.secret_store import SecretStore

    return supply(
        port(RotationTenants),
        RotationTenants(lambda: (secrets for _tenant, secrets in process().tenants.every_open(SecretStore))),
    )


def event_log_graph() -> tuple[GraphShape, dict[str, type[object]]]:
    """The graph a recorded store move opens, and what its root resolves."""
    from winter_fleet.hub.domain.observability.hub_events import HubEventLogService

    return StoreBacked(), {"events": HubEventLogService}


def stored_setting_keys_reader() -> StoredSettingKeys:
    """What ``init`` and ``migrate`` read the store's setting keys through, before the store has moved."""
    from winter_fleet.hub.store.internal.hub_settings_store import read_stored_setting_keys

    return read_stored_setting_keys


def event_log_opener(
    inputs: HubLocalCollaborators,
) -> Callable[[HubConfig], AbstractContextManager[HubEventLogService]]:
    """What ``init`` and ``migrate`` record a store move through: a store-backed root opened after the move."""
    from winter_fleet.hub.domain.observability.hub_events import HubEventLogService

    @contextmanager
    def open_event_log(config: HubConfig) -> Generator[HubEventLogService]:
        graph, collaborators = event_log_graph()
        with local_root(
            config,
            inputs,
            graph=graph,
            areas=(),
            values=(),
            owner="hub event log",
            collaborators=collaborators,
        ) as resolved:
            events = resolved["events"]
            assert isinstance(events, HubEventLogService)
            yield events

    return open_event_log
