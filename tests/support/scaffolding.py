"""Shared component-test scaffolding — a fully-wired hub over a tmp sqlite store.

Builds the store-backed ``host`` composition with the work-item read seam replaced by
:class:`FakeWorkSource` (``bzh:pluggable-seams``) and a clock the test can advance
(``bzh:injected-clock``)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import Awaitable, Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NotRequired, Required, TypedDict, cast, get_type_hints
from urllib.parse import urlparse

import httpx2
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, make_url
from sqlalchemy import insert as sa_insert
from sqlalchemy.sql.base import Executable
from typing_extensions import TypeIs

from tests.support import engine_lifecycle
from tests.support.chunk_stores import ChunkStores, build_chunk_stores
from tests.support.config_inputs import HUB_FLAGS, VERSION_WINDOW, create_hub_app
from tests.support.registry_overrides import ForgeRegistryBuild, replaced_adapters
from winter_fleet import __version__
from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.clock import ControlledClock, FixedClock, IClock
from winter_fleet.foundation.flags import FlagRegistry, Flags
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.foundation.project_colors import ProjectColor
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.overrides import OverrideSet
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry, Rewrites
from winter_fleet.foundation.registry.internal.translation import HUB_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver, ScopeValues
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.secrets.sealing import IKeyProvider
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.migrations import MigrationRunner
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.foundation.trace_spans import FinishedSpan
from winter_fleet.hub.api.auth_session import TENANT_HEADER
from winter_fleet.hub.api.version_window import HubVersionWindow
from winter_fleet.hub.auth.internal.grant_repository import GrantRepository
from winter_fleet.hub.auth.invitations import InvitationToken
from winter_fleet.hub.auth.memberships import MEMBERSHIP_ROLES
from winter_fleet.hub.auth.models import User
from winter_fleet.hub.auth.oauth.provider import IOAuthProvider
from winter_fleet.hub.auth.oauth.registry import OAuthProviderRegistry
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.composition import build_flow_driver, build_hub_settings, connections_for_engine
from winter_fleet.hub.config import AUTH_MODE_NONE, AuthConfig, HubConfig, LoginThrottleConfig, TranscriptCapsConfig
from winter_fleet.hub.config_defaults import DEFAULT_ACTION_PASS_SECONDS
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.delivery.action_pass import ACTION_PASS_GRACE
from winter_fleet.hub.delivery.action_registry import SHIPPED_ACTIONS, TEST_ACTIONS, HubActions
from winter_fleet.hub.delivery.flow_driver import FlowDriver, TickResult
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryTrace
from winter_fleet.hub.domain.chunk.model import (
    Chunk,
    ChunkFacts,
    HubWorkItem,
    WorkItemAuthor,
    WorkRef,
)
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.queue import READY_RANKING_LOCK
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.chunk.ports.work_sources import (
    IWorkAnnotator,
    IWorkCloser,
    WorkAnnotateError,
    WorkCloseError,
    WorkItemGoneError,
)
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.capabilities import IForgeOffers
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.config.credential_resolution import (
    CredentialChoice,
    held_token_credential,
    new_credential_slug,
    token_credential_draft,
)
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential, IReadCredentialRepository
from winter_fleet.hub.domain.config.forge_resolution import ForgeChoice
from winter_fleet.hub.domain.config.forges import (
    GITHUB_API_BASE,
    ForgeId,
    ForgeKindOffers,
    canonical_origin,
    forge_for_origin,
    origin_identity,
    suffixed_slug,
)
from winter_fleet.hub.domain.config.landing_policies import DEFAULT_LANDING_POLICY
from winter_fleet.hub.domain.config.repositories import RepositoryDraft
from winter_fleet.hub.domain.config.secrets import SecretAlreadyExists, SecretName
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, WorkSourceFields, WorkSourceId
from winter_fleet.hub.domain.delivery.flows import Submission, flow_lock
from winter_fleet.hub.domain.execution.auth.produces import PRODUCES_WARN
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_WARN
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.garden.scopes import Scope, ScopeSlug
from winter_fleet.hub.domain.graph.actions import SHIPPED_CATALOGUE, TEST_ACTION_SPECS
from winter_fleet.hub.domain.graph.model import Edge, Graph, Node
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.observability.analytics.extraction import ITurnEventExtractor
from winter_fleet.hub.domain.observability.egress.boot import EgressBoot, EgressPathKey
from winter_fleet.hub.domain.observability.egress.config import EgressConfig
from winter_fleet.hub.domain.observability.egress.ports import (
    EgressBatch,
    EgressFailure,
    EgressPass,
    FilesWritten,
    IEgressWriter,
    ManifestCommitted,
    PlacedFile,
)
from winter_fleet.hub.domain.observability.egress.sweep import EgressSweep
from winter_fleet.hub.domain.observability.tracing.sweep import TraceExportSweep
from winter_fleet.hub.domain.observability.transcripts import (
    EncodedTurns,
    TranscriptCaps,
    TranscriptSlice,
    transcript_chunk_lock,
    transcript_lane_lock,
)
from winter_fleet.hub.domain.operations.promote import PromoteService
from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
from winter_fleet.hub.domain.projects.bulk_resolve import BulkProjectResolver
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId
from winter_fleet.hub.domain.runners.registration import (
    IReadRunnerRegistry,
    RunnerAddition,
    RunnerCapability,
    RunnerRegistration,
)
from winter_fleet.hub.domain.runners.served import resolve_served
from winter_fleet.hub.domain.runners.version_window import VersionWindow
from winter_fleet.hub.domain.sweeps.names import SweepModes
from winter_fleet.hub.domain.tenancy.administration import DEFAULT_PROJECT_SLUG
from winter_fleet.hub.domain.urgency.model import NO_MARK, Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.order import FIRST_POSITION
from winter_fleet.hub.domain.urgency.settings import TenantSettings
from winter_fleet.hub.domain.work_items.editing import WorkItemEditService, mint_item
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.egress.factory import egress_boot
from winter_fleet.hub.egress.writer import validate_batch
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.forge.auth import IForgeAuthorizations
from winter_fleet.hub.forge.readiness import ICredentialProbe
from winter_fleet.hub.graphs import PACKAGED as GRAPHS_PACKAGED
from winter_fleet.hub.graphs import PackagedGraphs
from winter_fleet.hub.layout import DATA_DIRNAME
from winter_fleet.hub.live_config import ConfigObjectCache
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.process_root import (
    HUB_OWNER,
    HubProcess,
    open_store_backed,
    registered,
    store_backed_process,
    store_backed_values,
)
from winter_fleet.hub.runtime import Migrations
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener, NarrowedChunkPorts, NarrowedReads
from winter_fleet.hub.secrets import hub_key_provider
from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.errors import HubStoreConnections, HubStoreErrorFactory
from winter_fleet.hub.store.internal.chunk_record_store import ChunkRecordStore
from winter_fleet.hub.store.internal.config_apply_store import ConfigApplyStore
from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.credential_referrers import CredentialReferrersStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.forge_referrers import ForgeReferrersStore
from winter_fleet.hub.store.internal.graph_store import GraphStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore
from winter_fleet.hub.store.internal.project_position_store import ProjectPositionStore
from winter_fleet.hub.store.internal.project_store import ProjectStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.internal.scope_store import ScopeStore
from winter_fleet.hub.store.internal.secret_referrers import SecretReferrersStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.transcript_segment_store import TranscriptSegmentStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.scoped import (
    ScopedConnections,
    is_project_keyed,
    is_tenant_owned,
    statements_of,
)
from winter_fleet.hub.store.transactions import HubTransactions, connection_for, tenant_transactions
from winter_fleet.hub.system_artifacts import PACKAGED as SYSTEM_ARTIFACTS_PACKAGED
from winter_fleet.hub.system_artifacts import PackagedSystemArtifacts
from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION, AllProjects, StoreScope, TenantId
from winter_fleet.hub.work_sources.editor import IWorkEditor
from winter_fleet.hub.work_sources.internal.hub_work_source import HubWorkSource
from winter_fleet.hub.work_sources.source import (
    IWorkSource,
    IWorkSourceBatchReader,
    IWorkSourceBindings,
    IWorkSourceRegistry,
    WorkItem,
    WorkSourceError,
)

_GRAPH_T0 = datetime(2026, 1, 1, tzinfo=UTC)

# The shipped catalogue with the two test actions added — what a test hands graph validation.
TEST_CATALOGUE = SHIPPED_CATALOGUE.including(TEST_ACTION_SPECS)
# The shipped actions with the two test actions added — what an in-process hub serves.
TEST_HUB_ACTIONS = HubActions.of([*SHIPPED_ACTIONS.implementations.values(), *TEST_ACTIONS])


def first_color(colors: Sequence[ProjectColor]) -> ProjectColor:
    """A deterministic project-color pick: the first candidate, in palette order."""
    return colors[0]


def hub_store_connections(engine: Engine) -> ScopedConnections:
    """The ``hub/store/internal/`` seam every adapter test wires over its
    own migrated engine, confined to the store's only tenant — one helper so every
    adapter's test file constructs it identically."""
    return scoped_connections(engine, default_tenant(engine))


def scoped_connections(engine: Engine, tenant: TenantId) -> ScopedConnections:
    """The seam confined to ``tenant`` as the test names it, read from nowhere — for a store with no
    tenant to read: one built from the bare schema, one behind the tenant revision, one gone."""
    return hub_level_connections(engine).scoped(StoreScope(tenant))


def hub_level_connections(engine: Engine) -> HubStoreConnections:
    """The unscoped seam, for the adapters over global tables (identity, exports, cross-tenant reads)."""
    return HubStoreConnections(engine, HubStoreErrorFactory(get_logger("test")))


@contextmanager
def chunk_unit(store: ScopedConnections, *chunk_ids: str, keys: Sequence[LockKey] = ()) -> Generator[LockedTransaction]:
    """A hub unit over ``store`` graduated on ``chunk_ids`` — the authority a chunk-locked write
    requires, for a test writing straight through a store."""
    with HubTransactions(store).begin() as transaction:
        yield transaction.lock_set(chunks=chunk_ids, keys=keys)


@contextmanager
def flow_unit(store: ScopedConnections, submission: Submission) -> Generator[LockedTransaction]:
    """A hub unit over ``store`` graduated on ``submission``'s chunk and a lock per flow it holds — the authority a
    flow close or turn requires, for a test writing straight through the flow store."""
    with HubTransactions(store).begin() as transaction:
        yield transaction.lock_set(chunks=[submission.chunk_id], keys=[flow_lock(flow) for flow in submission.flows])


class SeedingTranscriptSegmentStore(TranscriptSegmentStore):
    """A :class:`TranscriptSegmentStore` whose ingest writes, called without a unit, each run in
    their own unit graduated on the record's chunk and its runner's lane, and whose accepted
    writes encode the record's turns when handed none — for a test seeding segments straight
    through the store rather than through the ingest that decides them."""

    def __init__(self, store: ScopedConnections) -> None:
        super().__init__(store)
        self._units = HubTransactions(store)

    @contextmanager
    def _own_unit(self, locks: list[LockKey]) -> Generator[LockedTransaction]:
        with self._units.begin() as transaction:
            yield transaction.lock_set(keys=locks)

    def _unit(
        self, transaction: LockedTransaction | None, runner_id: str, chunk_id: str | None = None
    ) -> contextlib.AbstractContextManager[LockedTransaction]:
        if transaction is not None:
            return contextlib.nullcontext(transaction)
        locks = [transcript_lane_lock(runner_id)]
        return self._own_unit(locks if chunk_id is None else [*locks, transcript_chunk_lock(chunk_id)])

    def set_high_water(
        self, runner_id: str, *, seq: int, at: datetime, transaction: LockedTransaction | None = None
    ) -> None:
        with self._unit(transaction, runner_id) as unit:
            super().set_high_water(runner_id, seq=seq, at=at, transaction=unit)

    def insert_accepted(
        self,
        record: TranscriptSlice,
        *,
        byte_count: int,
        at: datetime,
        turns: EncodedTurns | None = None,
        transaction: LockedTransaction | None = None,
    ) -> None:
        encoded = self.encode_turns(record) if turns is None else turns
        with self._unit(transaction, record.runner_id, record.chunk_id) as unit:
            super().insert_accepted(record, turns=encoded, byte_count=byte_count, at=at, transaction=unit)

    def insert_rejected(
        self,
        record: TranscriptSlice,
        *,
        byte_count: int,
        reason: str,
        at: datetime,
        transaction: LockedTransaction | None = None,
    ) -> None:
        with self._unit(transaction, record.runner_id, record.chunk_id) as unit:
            super().insert_rejected(record, byte_count=byte_count, reason=reason, at=at, transaction=unit)

    def update_to_accepted(
        self,
        record: TranscriptSlice,
        *,
        byte_count: int,
        at: datetime,
        turns: EncodedTurns | None = None,
        transaction: LockedTransaction | None = None,
    ) -> None:
        encoded = self.encode_turns(record) if turns is None else turns
        with self._unit(transaction, record.runner_id, record.chunk_id) as unit:
            super().update_to_accepted(record, turns=encoded, byte_count=byte_count, at=at, transaction=unit)

    def update_still_rejected(
        self,
        record: TranscriptSlice,
        *,
        byte_count: int,
        reason: str,
        at: datetime,
        transaction: LockedTransaction | None = None,
    ) -> None:
        with self._unit(transaction, record.runner_id, record.chunk_id) as unit:
            super().update_still_rejected(record, byte_count=byte_count, reason=reason, at=at, transaction=unit)


_default_tenants: weakref.WeakKeyDictionary[Engine, TenantId] = weakref.WeakKeyDictionary()


def add_tenant(engine: Engine, name: str) -> TenantId:
    """Add a tenant named ``name`` to the store under a freshly minted id, holding its ``default``
    project, as tenant administration would, and return its id. A store migrated past the urgency tables also holds its
    ``standard`` urgency and settings, and one past the roles table its built-in roles. Once a store holds two tenants,
    :func:`default_tenant` and :func:`stamp` no longer name one — a test adding one names the tenant on every raw read
    and write."""
    tenant = TenantId(Id.mint_at(IdPrefix.TENANT, _GRAPH_T0).value)
    project = Id.mint_at(IdPrefix.PROJECT, _GRAPH_T0).value
    with engine.begin() as conn:
        conn.execute(
            sa.insert(schema.tenants).values(tenant_id=tenant, name=name, created_at=_GRAPH_T0, created_by="test")
        )
        conn.execute(
            sa.insert(schema.projects).values(
                project_id=project,
                tenant_id=tenant,
                slug="default",
                name="Default",
                description="",
                color=ProjectColor.RED,
                revision=1,
                created_at=_GRAPH_T0,
            )
        )
    if not sa.inspect(engine).has_table(schema.urgencies.name):
        return tenant  # a store migrated to a revision before the urgency tables seeds no urgency
    connections = scoped_connections(engine, tenant)
    ctx = ChangeContext(actor="test", door=Door.API)
    standard, standard_change = Urgency.standard(ctx, at=_GRAPH_T0)
    UrgencyStore(connections).create(standard, mark=NO_MARK, position=FIRST_POSITION, change=standard_change)
    settings, settings_change = TenantSettings.seed(tenant, standard, ctx, at=_GRAPH_T0)
    TenantSettingsStore(connections).create(settings, change=settings_change)
    if sa.inspect(engine).has_table(schema.roles.name):
        GrantRepository(connections).seed_builtin_roles(at=_GRAPH_T0)
    return tenant


def close_tenant(engine: Engine, tenant: TenantId, *, by: str = "test", at: datetime = _GRAPH_T0) -> None:
    """Close ``tenant`` as a deletion's first step records it — one ``tenant_deletions`` row naming the tenant
    under its current name, ``by`` as its deleter and ``at`` as when it closed — so its scoped writes are refused
    from then on. Nothing else a close does in a running hub happens: a test closing a tenant a hub has cached
    refreshes what it needs, or closes through the container's ``TenantTeardown``."""
    tenants, deletions = schema.tenants, schema.tenant_deletions
    named = sa.select(
        tenants.c.tenant_id, tenants.c.name, sa.literal(by), sa.literal(at, type_=deletions.c.closed_at.type)
    ).where(tenants.c.tenant_id == tenant)
    with hub_level_connections(engine).write("close_tenant") as conn:
        closed = conn.execute(sa.insert(deletions).from_select(["tenant_id", "name", "deleted_by", "closed_at"], named))
    assert closed.rowcount == 1, f"close_tenant needs {tenant} among the store's tenants"


def default_tenant(engine: Engine) -> TenantId:
    """The store's only tenant — the one its first migration carried over — read once per engine.

    Raises when the store holds none or several: a test with a second tenant names the one it means."""
    cached = _default_tenants.get(engine)
    if cached is not None:
        return cached
    with engine.connect() as conn:
        ids = list(conn.execute(sa.select(schema.tenants.c.tenant_id)).scalars())
    if len(ids) != 1:
        raise AssertionError(f"default_tenant needs a store holding exactly one tenant; this one holds {len(ids)}")
    tenant = TenantId(ids[0])
    _default_tenants[engine] = tenant
    return tenant


def stamp(table: sa.Table, /, **values: Any) -> dict[str, Any]:
    """``values`` for a raw test insert into ``table``, carrying the store's tenant when the table is
    tenant-owned and the caller named none, and the row's tenant's project when the table is
    project-keyed and the caller named none — the keys a production write supplies: the scoped insert
    stamps the tenant, and the writer names the project.

    The tenant is a scalar subquery over ``tenants``, so a raw write needs no engine in hand; it names
    the store's only tenant, the same one ``default_tenant`` reads, and ``NULL`` when the store holds
    none or several — never one picked from many: a test with a second tenant names the one it means.
    The project is :func:`only_project_subquery` of the row's tenant, ``NULL`` unless it holds exactly one."""
    if is_tenant_owned(table) and "tenant_id" not in values:
        values["tenant_id"] = only_tenant_subquery()
    if is_project_keyed(table) and "project_id" not in values:
        tenant = values.get("tenant_id")
        values["project_id"] = only_project_subquery(tenant if isinstance(tenant, str) else None)
    return _with_scope_id(table, values)


#: The column each scope-linked table names its scope's slug by in a raw test seed, and whether the
#: table keeps that slug beside ``scope_id`` as its own label.
_SCOPE_SLUG_COLUMNS: dict[str, tuple[str, str, bool]] = {
    "scope_lifecycle_facts": ("slug", "scope_id", False),
    "routines": ("default_scope_slug", "default_scope_id", False),
    "routine_scopes": ("scope_slug", "scope_id", False),
    "work_item_runs": ("scope_slug", "scope_id", False),
    "findings": ("scope_slug", "scope_id", True),
    "finding_sets": ("scope_slug", "scope_id", True),
}


def _with_scope_id(table: sa.Table, values: dict[str, Any]) -> dict[str, Any]:
    """A raw seed's scope surrogate, as the scope adapters write it: a ``scopes`` row naming no
    ``scope_id`` gets a fresh ``scp_`` id; a row naming its scope by slug gets that slug's
    ``scope_id`` within the row's tenant."""
    if table.name == "scopes" and "scope_id" not in values:
        at = values.get("created_at")
        values["scope_id"] = Id.mint_at(IdPrefix.SCOPE, at if isinstance(at, datetime) else datetime.now(UTC)).value
        return values
    linked = _SCOPE_SLUG_COLUMNS.get(table.name)
    if linked is None:
        return values
    slug_column, id_column, keeps_slug = linked
    if id_column in values or slug_column not in values:
        return values
    slug = values[slug_column] if keeps_slug else values.pop(slug_column)
    tenant = values["tenant_id"]
    named = isinstance(tenant, str)
    project = values.get("project_id")
    # Raw SQL, which the tenant guard does not walk: the row's tenant may itself be the only-tenant
    # subquery, which the guard does not read as naming a tenant. The slug is looked up within the
    # row's project — the one it names, else its tenant's only one.
    tenant_sql = ":seed_scope_tenant" if named else _ONLY_TENANT_SQL
    project_sql = ":seed_scope_project" if isinstance(project, str) else _only_project_sql(tenant_sql)
    lookup = sa.text(
        f"SELECT scope_id FROM scopes WHERE slug = :seed_scope_slug AND tenant_id = ({tenant_sql})"
        f" AND project_id = ({project_sql})"
    )
    lookup = lookup.bindparams(
        seed_scope_slug=slug,
        **({"seed_scope_tenant": tenant} if named else {}),
        **({"seed_scope_project": project} if isinstance(project, str) else {}),
    )
    values[id_column] = lookup.columns(sa.column("scope_id", sa.String)).scalar_subquery()
    return values


_ONLY_TENANT_SQL = "SELECT tenant_id FROM tenants WHERE (SELECT count(*) FROM tenants) = 1"


def _only_project_sql(tenant_sql: str) -> str:
    """The project of the tenant ``tenant_sql`` selects, ``NULL`` unless that tenant holds exactly one."""
    return f"SELECT max(project_id) FROM projects WHERE tenant_id = ({tenant_sql}) HAVING count(*) = 1"


def only_project_subquery(tenant: str | None = None) -> sa.ScalarSelect[Any]:
    """``tenant``'s project as a scalar subquery — the store's only tenant's when ``tenant`` is ``None`` —
    ``NULL`` unless that tenant holds exactly one project.

    Raw SQL, which the tenant guard does not walk: the store's only tenant is itself a subquery, which
    the guard does not read as naming a tenant."""
    lookup = sa.text(_only_project_sql(":only_project_tenant" if tenant is not None else _ONLY_TENANT_SQL))
    if tenant is not None:
        lookup = lookup.bindparams(only_project_tenant=tenant)
    return lookup.columns(sa.column("project_id", sa.String)).scalar_subquery()


def default_project(engine: Engine, tenant: TenantId | None = None) -> str:
    """The id of ``tenant``'s only project — the store's only tenant's when ``tenant`` is ``None``.

    Raises when the tenant holds none or several: a test with a second project names the one it means."""
    tenant = tenant if tenant is not None else default_tenant(engine)
    projects = schema.projects
    with engine.connect() as conn:
        ids = list(conn.execute(sa.select(projects.c.project_id).where(projects.c.tenant_id == tenant)).scalars())
    if len(ids) != 1:
        raise AssertionError(f"default_project needs a tenant holding exactly one project; {tenant} holds {len(ids)}")
    return ids[0]


def default_urgency(engine: Engine, tenant: TenantId | None = None) -> UrgencyId:
    """The id of ``tenant``'s default urgency, as its settings name it — the store's only tenant's when ``tenant`` is
    ``None``."""
    tenant = tenant if tenant is not None else default_tenant(engine)
    settings = schema.tenant_settings
    with engine.connect() as conn:
        return UrgencyId(
            conn.execute(sa.select(settings.c.default_urgency_id).where(settings.c.tenant_id == tenant)).scalar_one()
        )


def project_record(hub: HubHarness, project_id: str) -> Project:
    """The stored ``Project`` ``project_id`` names — the loaded object a domain write takes in place of the id."""
    project = hub.default_adapter(IReadProjectRepository).get(ProjectId(project_id))
    assert project is not None, f"project_record needs {project_id} stored"
    return project


_SEEDER = ChangeContext(actor="test", door=Door.API)


def _project_authoring(
    engine: Engine, tenant: TenantId, *, at: datetime = _GRAPH_T0
) -> tuple[ProjectAuthoring, ProjectStore]:
    conns = scoped_connections(engine, tenant)
    projects = ProjectStore(conns)
    links = ProjectLinkStore(conns)
    return ProjectAuthoring(
        projects=projects,
        links=links,
        positions=ProjectPositionStore(conns, links=links),
        pick=first_color,
        clock=FixedClock(at),
    ), projects


def seed_project(engine: Engine, slug: str, *, tenant: TenantId | None = None, at: datetime = _GRAPH_T0) -> ProjectId:
    """Create a project named ``slug`` in ``tenant`` — the store's only tenant when ``None`` — through project
    authoring at ``at``, its create change row included, and return its id. Once the tenant holds two projects, a write that
    names none is refused: the test names the project on every write it makes from then on."""
    authoring, _ = _project_authoring(engine, tenant if tenant is not None else default_tenant(engine), at=at)
    return authoring.create(slug, slug, _SEEDER).project_id


def retire_credential(target: HubHarness | TenantHarness | TestClient, slug: str) -> None:
    """Retire the credential ``slug`` names, so the secret it reads may retire too. A client of a hosted hub names its one open tenant."""
    if isinstance(target, TestClient):
        app = cast(FastAPI, target.app)
        process: HubProcess = app.state.hub_process
        scope = StoreScope(only_tenant(app))
    else:
        process, scope = target.process, StoreScope(target.tenant)
    credential = process.tenants.resolve(scope, IReadCredentialRepository).resolve(slug)
    assert credential is not None, slug
    process.tenants.resolve(scope, ConfigAuthoring).retire_credential(credential, OP)


def link_project(
    engine: Engine,
    *,
    project: str | None = None,
    source: str | None = None,
    repository: str | None = None,
    tenant: TenantId | None = None,
) -> None:
    """Link ``project`` — ``tenant``'s only project when ``None`` — to the work source ``source`` and/or the
    repository ``repository``, through project authoring: a first link, or a relink of one it unlinked. ``tenant``
    is the store's only tenant when ``None``. The named records must be stored in that tenant."""
    tenant = tenant if tenant is not None else default_tenant(engine)
    authoring, projects = _project_authoring(engine, tenant)
    record = projects.get(ProjectId(project if project is not None else default_project(engine, tenant)))
    assert record is not None, f"link_project needs {project} among {tenant}'s projects"
    conns = scoped_connections(engine, tenant)
    if source is not None:
        work_source = WorkSourceRecordStore(conns).resolve(source)
        assert work_source is not None, f"link_project needs the work source {source} stored in {tenant}"
        authoring.link_source(record, work_source, _SEEDER)
    if repository is not None:
        stored = RepositoryRecordStore(conns).resolve(repository)
        assert stored is not None, f"link_project needs the repository {repository} stored in {tenant}"
        authoring.link_repository(record, stored, _SEEDER)


def seed_scope(conns: ScopedConnections, slug: str, *, at: datetime, project_id: str | None = None) -> str:
    """Store a scope named ``slug`` in ``project_id`` — ``conns``' tenant's only project when ``None`` — through
    its adapter unless the project stores one — the parent a run, link or finding naming ``slug`` needs — and
    return its ``scope_id``."""
    project = project_id if project_id is not None else _only_project_of(conns)
    record, change = Scope.new(ScopeSlug.parse(slug), "", OP, project_id=project, at=at)
    return ScopeStore(conns).ensure(record, change=change).scope_id


def _only_project_of(conns: ScopedConnections) -> str:
    """The id of ``conns``' tenant's only project; raises when it holds none or several."""
    projects = schema.projects
    with conns.read("only_project_of") as conn:
        ids: list[str] = list(conn.execute(conns.select(projects, projects.c.project_id)).scalars())
    if len(ids) != 1:
        raise AssertionError(f"the tenant must hold exactly one project; it holds {len(ids)}")
    return ids[0]


def only_tenant_subquery() -> sa.ScalarSelect[Any]:
    """The store's only tenant as a scalar subquery, ``NULL`` unless ``tenants`` holds exactly one row."""
    tenants = schema.tenants
    holds_one = sa.select(sa.func.count()).select_from(tenants).correlate(None).scalar_subquery() == 1
    return sa.select(tenants.c.tenant_id).where(holds_one).scalar_subquery()


def hub_scoped[E: Executable](statement: E) -> E:
    """``statement`` marked deliberately cross-tenant: a test's raw read or write of the store as a whole,
    exempt from the tenant statement guard."""
    return statement.execution_options(**{HUB_SCOPED_OPTION: True})


def hub_scoped_engine(engine: Engine) -> Engine:
    """``engine`` with every statement marked cross-tenant: a migration test's store, seeded and probed at
    revisions older than the live schema, where no tenant scope applies."""
    return engine.execution_options(**{HUB_SCOPED_OPTION: True})


OP = ChangeContext(actor="op", door=Door.API)

#: The clock a test's hub migration hands the revisions that stamp a time (``migration_clock``).
MIGRATION_CLOCK = FixedClock(datetime(2026, 7, 12, tzinfo=UTC))


def configured_core(engine: Engine, root: Path, *, clock: IClock) -> HubProcess:
    """A store-backed hub process over ``engine`` whose boot config is rooted at ``root``, so its secret keys are the
    ones ``hub_key_provider({}, data_dir=root / "data")`` holds — the process a test resolves its tenants' configured
    adapters through. The caller closes it."""
    config = HubConfig(root=root, db_url=str(engine.url))
    return open_store_backed(
        connections_for_engine(engine),
        clock=clock,
        actions=TEST_HUB_ACTIONS,
        config=config,
        platform_tracing=DisabledPlatformTracing(),
        environ={},
        egress_boot=egress_boot(config.egress, None),
    )


def overridden_core(
    connections: HubStoreConnections,
    *,
    clock: IClock,
    config: HubConfig,
    platform_tracing: IPlatformTracing,
    actions: HubActions,
    overrides: Callable[[RecordingRegistry], Rewrites],
    settings: HubSettingsGraph | None = None,
    versions: HubVersionWindow | None = None,
    trace_exporter: ITraceExporter | None = None,
    tracing: TracingSettings | None = None,
    egress: EgressBoot | None = None,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    system_artifacts: PackagedSystemArtifacts = SYSTEM_ARTIFACTS_PACKAGED,
) -> HubProcess:
    """A store-backed hub process whose registered graph carries the test root's ``overrides``, over an empty
    environment and the packaged ``graphs`` set; its trace export runs over a lent ``trace_exporter``, and its fact
    export as ``egress`` booted."""
    registry = registered(
        store_backed=True,
        settings=settings is not None,
        versions=versions is not None,
        trace_export=trace_exporter is not None,
        egress_export=egress is not None and egress.on(),
        controlled_clock=isinstance(clock, ControlledClock),
    )
    values = store_backed_values(
        connections,
        clock=clock,
        config=config,
        platform_tracing=platform_tracing,
        environ={},
        actions=actions,
        settings=settings,
        versions=versions,
        trace_exporter=trace_exporter,
        tracing=tracing,
        egress_boot=egress,
        graphs=graphs,
        system_artifacts=system_artifacts,
    )
    owner = build_container(registry, HUB_LIFETIMES, owner=HUB_OWNER, values=values, overrides=overrides(registry))
    return store_backed_process(owner)


def second_core(hub: HubHarness) -> HubProcess:
    """A second store-backed hub process over ``hub``'s store and boot config, beside the one its app serves."""
    assert hub.config is not None
    return open_store_backed(
        connections_for_engine(hub.engine),
        clock=hub.clock,
        config=hub.config,
        platform_tracing=DisabledPlatformTracing(),
        environ={},
        actions=TEST_HUB_ACTIONS,
        egress_boot=egress_boot(hub.config.egress, None),
    )


@dataclass(frozen=True)
class TenantLive:
    """A tenant's built-object cache and its forge authorization boundary, as its container scope holds them."""

    objects: ConfigObjectCache
    authorizations: IForgeAuthorizations


def tenant_live(tenant: Resolver) -> TenantLive:
    """The cache and authorization boundary of the tenant whose container scope ``tenant`` resolves through."""
    return TenantLive(tenant.get(ConfigObjectCache), tenant.get(IForgeAuthorizations))


def config_authoring(
    engine: Engine,
    *,
    keys: IKeyProvider,
    clock: IClock,
    offers: IForgeOffers | None = None,
) -> ConfigAuthoring:
    """The one configured-record writer over ``engine``, sealing under ``keys`` and asking ``offers`` what a forge
    offers — each forge kind's own set when none is given."""
    store = hub_store_connections(engine)
    return ConfigAuthoring(
        work_sources=WorkSourceRecordStore(store),
        repositories=RepositoryRecordStore(store),
        forges=ForgeRecordStore(store),
        credentials=CredentialRecordStore(store),
        offers=ForgeKindOffers() if offers is None else offers,
        secrets=SecretStore(store),
        cipher=secret_cipher(keys),
        apply_writer=ConfigApplyStore(store),
        import_writer=ConfigImportStore(store),
        transactions=HubTransactions(store),
        secret_references=SecretReferrersStore(store),
        forge_references=ForgeReferrersStore(store),
        credential_references=CredentialReferrersStore(store),
        clock=clock,
    )


def chunk_stores(engine: Engine, clock: IClock) -> ChunkStores:
    """All chunk-seam adapters over one engine/clock, bundled the same shape
    ``src/winter_fleet/hub/composition.py`` wires in production (:func:`build_chunk_stores`) — the
    store-level test's own single-object fixture-setup convenience a per-seam physical
    split would otherwise take from it. A test calls ``stores.<seam>.<method>(...)`` in
    place of the old single ``ChunkStore``'s bare method call."""
    store = hub_store_connections(engine)
    return build_chunk_stores(store, clock)


@contextmanager
def keyed_unit(engine: Engine, keys: Iterable[LockKey]) -> Generator[LockedTransaction]:
    """A hub unit over ``engine`` graduated on ``keys`` — the authority a write straight through a store requires, for
    a test seeding records past the domain's verbs."""
    with HubTransactions(hub_store_connections(engine)).begin() as transaction:
        yield transaction.lock_set(keys=sorted(set(keys)))


@contextmanager
def ranking_unit(engine: Engine, *, lock: LockKey = READY_RANKING_LOCK) -> Generator[LockedTransaction]:
    """A hub unit over ``engine`` graduated on one list's ranking ``lock`` — the authority a
    position write requires, for a test seeding positions straight through the queue store."""
    with HubTransactions(hub_store_connections(engine)).begin() as transaction:
        yield transaction.lock_set(keys=[lock])


def seed_promote(
    stores: ChunkStores, engine: Engine, chunk_id: str, *, at: datetime, position: float | None = None
) -> int:
    """Promote ``chunk_id`` in its own unit locking the chunk and :data:`READY_RANKING_LOCK`.

    ``position`` defaults to ``at``'s unix timestamp — the ready-queue's own fallback sort key for
    a promotion with no explicit position, so a seed ranks as an unpositioned promotion would.
    Returns the freshly-written ``chunk_promoted.id``."""
    with HubTransactions(hub_store_connections(engine)).begin() as transaction:
        locked = transaction.lock_set(chunks=[chunk_id], keys=[READY_RANKING_LOCK])
        return stores.queue.record_promote_with_position(
            chunk_id, position=at.timestamp() if position is None else position, at=at, transaction=locked
        )


def make_graph(
    graph_id: str,
    name: str,
    *,
    entry_node_id: str = "nd_entry",
    nodes: list[Node] | None = None,
    edges: list[Edge] | None = None,
    created_at: datetime = _GRAPH_T0,
) -> Graph:
    """A minimal :class:`Graph` — defaults to no nodes/edges, a fixed ``created_at``."""
    return Graph(
        graph_id=graph_id,
        name=name,
        entry_node_id=entry_node_id,
        nodes=nodes if nodes is not None else [],
        edges=edges if edges is not None else [],
        created_at=created_at,
    )


class InMemoryTraceExporter:
    """An in-process :class:`ITraceExporter` — records each batch it accepts.

    ``fail`` set makes every export refuse its batch; ``raises`` makes it raise instead.
    ``attempts`` counts every call, accepted or not."""

    def __init__(self) -> None:
        self.batches: list[tuple[FinishedSpan, ...]] = []
        self.attempts = 0
        self.fail = False
        self.raises = False

    def export(self, spans: Sequence[FinishedSpan]) -> bool:
        self.attempts += 1
        if self.raises:
            raise RuntimeError("in-memory trace exporter told to raise")
        if self.fail:
            return False
        self.batches.append(tuple(spans))
        return True

    @property
    def spans(self) -> list[FinishedSpan]:
        return [span for batch in self.batches for span in batch]


class FakeWorkSource:
    """An in-process :class:`IWorkSource` — canned title + body + comments per pointer ref.

    Keyed on ``pointer.ref`` rather than a URL; ``by_ref``/``fail_refs`` override or fail
    specific refs to exercise per-pointer forge-failure degradation."""

    def __init__(
        self,
        *,
        name: str = "default",
        repo: str = "acme/widget",
        title: str = "issue title",
        body: str = "issue body",
        comments: list[str] | None = None,
        by_ref: dict[str, WorkItem] | None = None,
        fail_refs: set[str] | None = None,
    ) -> None:
        self.name = name
        self.repo = repo
        self.title = title
        self.body = body
        self.comments = comments or []
        self.by_ref = by_ref or {}
        self.fail_refs = fail_refs or set()
        self.fetched: list[str] = []

    def parse(self, token: str) -> WorkRef | None:
        """``{name}:{ref}`` or ``{name}#{ref}``; ``None`` otherwise — no URL grammar, and
        any non-empty ``ref`` shape is accepted."""
        for sep_char in (":", "#"):
            prefix, sep, ref = token.partition(sep_char)
            if sep and prefix == self.name and ref:
                return WorkRef(source=self.name, ref=ref)
        return None

    def fetch(self, pointer: WorkRef) -> WorkItem:
        self.fetched.append(pointer.ref)
        if pointer.ref in self.fail_refs:
            raise WorkSourceError(f"forge unreachable for {pointer.ref}")
        if pointer.ref in self.by_ref:
            return self.by_ref[pointer.ref]
        return WorkItem(body=self.body, title=self.title, comments=list(self.comments))

    def label(self, pointer: WorkRef) -> str | None:
        return f"{self.name}#{pointer.ref}"

    def web_url(self, pointer: WorkRef, *, live_holder: str | None) -> str | None:
        return f"http://forge.local/{self.repo}/issues/{pointer.ref}"

    def forge_reference(self, pointer: WorkRef) -> str | None:
        return f"{self.repo}#{pointer.ref}"


_fake_work_source_conforms: type[IWorkSource] = FakeWorkSource


class FakeBatchWorkSource(FakeWorkSource):
    """A :class:`FakeWorkSource` that also reads in batches; ``batches`` logs each call's refs and its comments flag."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.batches: list[tuple[list[str], bool]] = []

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        self.batches.append(([p.ref for p in pointers], include_comments))
        result: dict[WorkRef, WorkItem | WorkSourceError] = {}
        for pointer in pointers:
            try:
                item = super().fetch(pointer)
            except WorkSourceError as exc:
                result[pointer] = exc
            else:
                result[pointer] = item if include_comments else replace(item, comments=[])
        return result


class WorkSourceRegistry:
    """A dict-backed work-source registry — the test double for the store-backed one.

    ``annotators``/``closers``/``editors`` are each a subset of ``sources``, so an absent key has no
    write half; ``label_clearers`` holds every forge source's annotator, reached only to clear labels. ``slugs`` maps
    a key to the slug it displays under, the key itself when absent."""

    def __init__(
        self,
        sources: Mapping[str, IWorkSource] | None = None,
        annotators: Mapping[str, IWorkAnnotator] | None = None,
        closers: Mapping[str, IWorkCloser] | None = None,
        editors: Mapping[str, IWorkEditor] | None = None,
        label_clearers: Mapping[str, IWorkAnnotator] | None = None,
        slugs: Mapping[str, str] | None = None,
    ) -> None:
        self._slugs = dict(slugs or {})
        self._sources = dict(sources or {})
        self._annotators = dict(annotators or {})
        self._closers = dict(closers or {})
        self._editors = dict(editors or {})
        self._label_clearers = {**dict(label_clearers or {}), **self._annotators}

    def get(self, source: str) -> IWorkSource | None:
        return self._sources.get(source)

    def names(self) -> list[str]:
        return [self.source_label(key) for key in self._sources]

    def source_label(self, source: str) -> str:
        return self._slugs.get(source, source)

    def rename(self, source: str, slug: str) -> None:
        """Display ``source`` under ``slug`` from now on."""
        self._slugs[source] = slug

    def label(self, pointer: WorkRef) -> str:
        source = self._sources.get(pointer.source)
        rendered = source.label(pointer) if source is not None else None
        return rendered if rendered is not None else f"{self.source_label(pointer.source)}#{pointer.ref}"

    def annotator(self, source: str) -> IWorkAnnotator | None:
        return self._annotators.get(source)

    def annotating_ids(self) -> list[str]:
        return list(self._annotators.keys())

    def label_clearer(self, source: str) -> IWorkAnnotator | None:
        return self._label_clearers.get(source)

    def closer(self, source: str) -> IWorkCloser | None:
        return self._closers.get(source)

    def editor(self, source: str) -> IWorkEditor | None:
        return self._editors.get(source)

    def batch_reader(self, source: str) -> IWorkSourceBatchReader | None:
        bound = self._sources.get(source)
        return bound if isinstance(bound, IWorkSourceBatchReader) else None

    def bindings(self, sources: Iterable[str]) -> IWorkSourceBindings:
        return _FakeWorkSourceBindings(self, frozenset(sources))

    def resolve(self, token: str) -> WorkRef | None:
        for source in self._sources.values():
            pointer = source.parse(token)
            if pointer is not None:
                return pointer
        return None


_work_source_registry_conforms: type[IWorkSourceRegistry] = WorkSourceRegistry


class _FakeWorkSourceBindings:
    """:class:`WorkSourceRegistry`'s bindings, answered by its own singular lookups."""

    def __init__(self, registry: WorkSourceRegistry, sources: frozenset[str]) -> None:
        self._registry = registry
        self._sources = sources

    def _bound(self, source: str) -> str:
        if source not in self._sources:
            raise KeyError(source)
        return source

    def get(self, source: str) -> IWorkSource | None:
        return self._registry.get(self._bound(source))

    def closer(self, source: str) -> IWorkCloser | None:
        return self._registry.closer(self._bound(source))

    def annotator(self, source: str) -> IWorkAnnotator | None:
        return self._registry.annotator(self._bound(source))

    def label_clearer(self, source: str) -> IWorkAnnotator | None:
        return self._registry.label_clearer(self._bound(source))

    def source_label(self, source: str) -> str:
        return self._registry.source_label(self._bound(source))

    def label(self, pointer: WorkRef) -> str:
        self._bound(pointer.source)
        return self._registry.label(pointer)


class FakeAnnotator:
    """An in-process :class:`IWorkAnnotator` — an in-memory ``{ref: {markers}}`` map,
    plus call logs a test asserts against. ``fail_refs`` raises
    :class:`WorkAnnotateError` for a ref's own :meth:`set_status`/:meth:`clear_status`,
    mirroring :class:`FakeWorkSource`'s own per-pointer failure knob."""

    def __init__(
        self,
        *,
        initial: dict[WorkRef, set[WorkStatusMarker]] | None = None,
        fail_refs: set[str] | None = None,
    ) -> None:
        self._marks: dict[WorkRef, set[WorkStatusMarker]] = {
            ref: set(markers) for ref, markers in (initial or {}).items()
        }
        self.fail_refs = fail_refs or set()
        self.set_calls: list[tuple[WorkRef, WorkStatusMarker]] = []
        self.clear_calls: list[WorkRef] = []
        self.read_calls = 0

    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        if pointer.ref in self.fail_refs:
            raise WorkAnnotateError(f"boom setting {marker.value} on {pointer.ref}")
        self.set_calls.append((pointer, marker))
        self._marks[pointer] = {marker}

    def clear_status(self, pointer: WorkRef) -> None:
        if pointer.ref in self.fail_refs:
            raise WorkAnnotateError(f"boom clearing {pointer.ref}")
        self.clear_calls.append(pointer)
        self._marks.pop(pointer, None)

    def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
        self.read_calls += 1
        return {ref: frozenset(markers) for ref, markers in self._marks.items() if markers}


_fake_annotator_conforms: type[IWorkAnnotator] = FakeAnnotator


class FakeCloser:
    """An in-process :class:`IWorkCloser` — an in-memory ``{ref: outcome}`` map plus
    a call log a test asserts against. ``gone_refs`` raises
    :class:`WorkItemGoneError`; ``fail_refs`` raises a bare :class:`WorkCloseError`; ``rate_refs``
    raises a :class:`WorkCloseError` carrying its ref's ``retry_after``."""

    def __init__(
        self,
        *,
        gone_refs: set[str] | None = None,
        fail_refs: set[str] | None = None,
        rate_refs: dict[str, datetime] | None = None,
    ) -> None:
        self.gone_refs = gone_refs or set()
        self.fail_refs = fail_refs or set()
        self.rate_refs = rate_refs or {}
        self.closed: list[WorkRef] = []
        self.traces: list[DeliveryTrace | None] = []

    def close(self, pointer: WorkRef, *, trace: DeliveryTrace | None) -> None:
        if pointer.ref in self.gone_refs:
            raise WorkItemGoneError(f"{pointer.ref} no longer exists")
        if pointer.ref in self.fail_refs:
            raise WorkCloseError(f"boom closing {pointer.ref}")
        if pointer.ref in self.rate_refs:
            raise WorkCloseError(f"budget low closing {pointer.ref}", retry_after=self.rate_refs[pointer.ref])
        self.closed.append(pointer)
        self.traces.append(trace)


_fake_closer_conforms: type[IWorkCloser] = FakeCloser


class _OmitTitle:
    """The sentinel a test uses to make :func:`github_double` omit ``title`` from the payload."""

    def __repr__(self) -> str:
        return "OMIT_TITLE"


OMIT_TITLE = _OmitTitle()
"""Sentinel — a forge payload with no ``title`` key at all (real GitHub never sends this)."""


class ForgeIssue(TypedDict, total=False):
    """One issue a :func:`github_double` serves — ``title`` may be ``None`` or :data:`OMIT_TITLE` to model the
    degenerate shapes, and ``comments`` grows as the double takes posts."""

    title: str | None | _OmitTitle
    body: Required[str]
    comments: list[str]


class ForgePull(TypedDict):
    """One pull request the double holds."""

    head: str
    base: str
    merged: bool
    state: str
    merge_commit_sha: str | None


class ForgeIssueState(TypedDict):
    """An issue's state as the double last had it patched."""

    state: str
    state_reason: str | None


class ForgeState(TypedDict):
    """A :func:`github_double`'s mutable state — a test seeds and reads it through :func:`forge_state`."""

    next_pull: int
    pulls: dict[int, ForgePull]
    repo_labels: dict[str, set[str]]
    repo_label_colors: dict[str, str | None]
    issue_labels: dict[str, set[str]]
    issue_state: dict[str, ForgeIssueState]
    pr_numbers: set[int]
    issues: dict[str, ForgeIssue]
    forbidden: bool
    label_add_forbidden: bool
    #: Every request the double has answered, as ``METHOD /path``.
    requests: list[str]


class _IssueStateBody(TypedDict):
    state: str
    state_reason: NotRequired[str | None]


class _CommentBody(TypedDict):
    body: str


class _GraphqlBody(TypedDict):
    query: str
    variables: dict[str, str]


class _PullBody(TypedDict):
    head: str
    base: str


class _MergeBody(TypedDict):
    sha: NotRequired[str | None]


class _LabelBody(TypedDict):
    name: str
    color: NotRequired[str | None]


class ForgeDouble(TestClient):
    """A :func:`github_double`'s client — a ``TestClient`` carrying the double's :class:`ForgeState`."""

    def __init__(self, app: FastAPI, state: ForgeState) -> None:
        super().__init__(app)
        self.forge_state = state

    def request(self, method: str, url: Any, **kwargs: Any) -> Any:
        """The request, with any per-request ``timeout`` dropped: the double answers in process, so no network wait
        is left for one to bound, and ``TestClient`` refuses one."""
        kwargs.pop("timeout", None)
        return super().request(method, url, **kwargs)


def github_double(
    *,
    conflict_branches: set[str] | None = None,
    issues: dict[str, ForgeIssue] | None = None,
    pull_numbers: set[int] | None = None,
) -> ForgeDouble:
    """A tiny GitHub-shaped forge double for the real HTTP adapters.

    Exercises the adapter HTTP shaping against a minimal GitHub-REST-v3 surface — issue
    read + comments, PR create + merge, and label routes — without coupling this repo to
    ``blizzard-mock`` as a dev dependency. Wrapped in a ``TestClient``."""
    from fastapi.responses import JSONResponse

    conflict = conflict_branches or set()
    issue_store: dict[str, ForgeIssue] = issues or {}
    app = FastAPI()
    state: ForgeState = {
        "next_pull": 1,
        "pulls": {},
        "repo_labels": {},
        "repo_label_colors": {},
        "issue_labels": {},
        "issue_state": {},
        "pr_numbers": set(pull_numbers or set()),
        "issues": issue_store,
        "forbidden": False,
        "label_add_forbidden": False,
        "requests": [],
    }

    @app.middleware("http")
    async def log_request(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        state["requests"].append(f"{request.method} {request.url.path}")
        return await call_next(request)

    @app.post("/graphql")
    def graphql(body: _GraphqlBody) -> JSONResponse:
        """The adapter's batch query: one aliased ``i{number}`` field per issue, one this double holds no issue for
        answered null with an error at its path."""
        owner, repo = body["variables"]["owner"], body["variables"]["name"]
        repository: dict[str, object] = {}
        errors: list[dict[str, object]] = []
        for number in re.findall(r"\bi(\d+): issueOrPullRequest", body["query"]):
            alias = f"i{number}"
            data = issue_store.get(f"{owner}/{repo}#{number}")
            if data is None:
                repository[alias] = None
                errors.append({"message": "Could not resolve", "path": ["repository", alias]})
                continue
            title = data.get("title", f"issue {number}")
            node: dict[str, object] = {"body": data["body"]}
            if not isinstance(title, _OmitTitle):
                node["title"] = title
            if "comments(first: 100)" in body["query"]:
                node["comments"] = {"nodes": [{"body": c} for c in data.get("comments", [])[:100]]}
            repository[alias] = node
        return JSONResponse(content={"data": {"repository": repository}, "errors": errors})

    @app.get("/repos/{owner}/{repo}/issues/{number}")
    def get_issue(owner: str, repo: str, number: int) -> JSONResponse:
        key = f"{owner}/{repo}#{number}"
        data = issue_store.get(key, ForgeIssue(body=f"issue {number}", comments=[]))
        payload: dict[str, object] = {"number": number, "body": data["body"]}
        # A double laxer than the forge it stands for would hide bugs, so ``title`` is
        # present by default and a test opts into the degenerate shapes explicitly.
        title = data.get("title", f"issue {number}")
        if not isinstance(title, _OmitTitle):
            payload["title"] = title
        return JSONResponse(content=payload)

    @app.patch("/repos/{owner}/{repo}/issues/{number}")
    def update_issue_state(owner: str, repo: str, number: int, body: _IssueStateBody) -> JSONResponse:
        if (forbidden := _forbidden_if_armed()) is not None:
            return forbidden
        # A number the double's fixed issue store doesn't know about is the "gone"
        # case a closer must surface distinctly from a generic failure.
        issue_state = state["issue_state"]
        key = f"{owner}/{repo}#{number}"
        if key not in issue_store and key not in issue_state:
            return JSONResponse(status_code=404, content={"message": "Not Found"})
        issue_state[key] = {"state": body["state"], "state_reason": body.get("state_reason")}
        return JSONResponse(status_code=200, content={"number": number, **issue_state[key]})

    @app.get("/repos/{owner}/{repo}/issues/{number}/comments")
    def get_comments(
        request: Request, owner: str, repo: str, number: int, page: int = 1, per_page: int = 30
    ) -> JSONResponse:
        key = f"{owner}/{repo}#{number}"
        if key not in issue_store and key not in state["issue_state"]:
            return JSONResponse(status_code=404, content={"message": "Not Found"})
        issue = issue_store.get(key)
        comments = issue.get("comments", []) if issue is not None else []
        chunk = comments[(page - 1) * per_page : page * per_page]
        headers: dict[str, str] = {}
        if page * per_page < len(comments):
            headers["Link"] = f'<{request.url.include_query_params(page=page + 1, per_page=per_page)}>; rel="next"'
        return JSONResponse(content=[{"body": c} for c in chunk], headers=headers)

    @app.post("/repos/{owner}/{repo}/issues/{number}/comments")
    def post_comment(owner: str, repo: str, number: int, body: _CommentBody) -> JSONResponse:
        key = f"{owner}/{repo}#{number}"
        if key not in issue_store:
            return JSONResponse(status_code=404, content={"message": "Not Found"})
        issue_store[key].setdefault("comments", []).append(body["body"])
        return JSONResponse(status_code=201, content={"body": body["body"]})

    @app.post("/repos/{owner}/{repo}/pulls")
    def create_pull(owner: str, repo: str, body: _PullBody) -> JSONResponse:
        pulls = state["pulls"]
        if any(p["state"] == "open" and p["head"] == body["head"] for p in pulls.values()):
            # GitHub 422s a second PR for the same head — the redelivery reuse path.
            return JSONResponse(status_code=422, content={"message": "A pull request already exists"})
        number = state["next_pull"]
        state["next_pull"] = number + 1
        pulls[number] = {
            "head": body["head"],
            "base": body["base"],
            "merged": False,
            "state": "open",
            "merge_commit_sha": None,
        }
        return JSONResponse(
            status_code=201,
            content={
                "number": number,
                "html_url": f"http://forge/{owner}/{repo}/pull/{number}",
                "head": {"ref": body["head"]},
            },
        )

    @app.get("/repos/{owner}/{repo}/pulls")
    def list_pulls(owner: str, repo: str, state_: str = "open") -> JSONResponse:
        return JSONResponse(
            content=[
                {
                    "number": n,
                    "head": {"ref": p["head"]},
                    "state": p["state"],
                    "html_url": f"http://forge/{owner}/{repo}/pull/{n}",
                }
                for n, p in state["pulls"].items()
                if p["state"] == state_
            ]
        )

    @app.get("/repos/{owner}/{repo}/pulls/{number}")
    def get_pull(owner: str, repo: str, number: int) -> JSONResponse:
        p = state["pulls"].get(number)
        return JSONResponse(
            content={
                "number": number,
                "head": {"ref": p["head"] if p is not None else None},
                "merged": p["merged"] if p is not None else False,
                "state": p["state"] if p is not None else "open",
                "merge_commit_sha": p["merge_commit_sha"] if p is not None else None,
            }
        )

    @app.put("/repos/{owner}/{repo}/pulls/{number}/merge")
    def merge_pull(owner: str, repo: str, number: int, body: _MergeBody) -> JSONResponse:
        pull = state["pulls"].get(number)
        if pull is not None and pull["head"] in conflict:
            return JSONResponse(status_code=409, content={"message": "not mergeable"})
        merge_sha = f"merged-{body.get('sha')}"
        if pull is not None:
            pull.update({"merged": True, "state": "closed", "merge_commit_sha": merge_sha})
        return JSONResponse(status_code=200, content={"sha": merge_sha, "merged": True, "message": "ok"})

    def _forbidden_if_armed() -> JSONResponse | None:
        """The ``forbidden`` lever a test arms via ``forge_state(client)["forbidden"]
        = True`` — an insufficient-scope 403 (the rate-limit 403 is not modelled)."""
        if state["forbidden"]:
            return JSONResponse(status_code=403, content={"message": "Resource not accessible by integration"})
        return None

    @app.post("/repos/{owner}/{repo}/labels")
    def create_repo_label(owner: str, repo: str, body: _LabelBody) -> JSONResponse:
        if (forbidden := _forbidden_if_armed()) is not None:
            return forbidden
        repo_labels = state["repo_labels"].setdefault(f"{owner}/{repo}", set())
        name = body["name"]
        if name in repo_labels:
            return JSONResponse(status_code=422, content={"message": "already_exists"})
        repo_labels.add(name)
        state["repo_label_colors"][name] = body.get("color")
        return JSONResponse(status_code=201, content={"name": name})

    @app.post("/repos/{owner}/{repo}/issues/{number}/labels")
    def add_issue_labels(owner: str, repo: str, number: int, body: list[str]) -> JSONResponse:
        if (forbidden := _forbidden_if_armed()) is not None:
            return forbidden
        # `label_add_forbidden` fails only this route; the broad `forbidden` lever can't
        # isolate an add failure since it trips the bootstrap POST first.
        if state["label_add_forbidden"]:
            return JSONResponse(status_code=403, content={"message": "Resource not accessible by integration"})
        key = f"{owner}/{repo}#{number}"
        issue_labels = state["issue_labels"].setdefault(key, set())
        issue_labels.update(body)
        return JSONResponse(status_code=200, content=[{"name": name} for name in sorted(issue_labels)])

    @app.delete("/repos/{owner}/{repo}/issues/{number}/labels/{name}")
    def remove_issue_label(owner: str, repo: str, number: int, name: str) -> JSONResponse:
        if (forbidden := _forbidden_if_armed()) is not None:
            return forbidden
        key = f"{owner}/{repo}#{number}"
        issue_labels = state["issue_labels"].setdefault(key, set())
        if name not in issue_labels:
            return JSONResponse(status_code=404, content={"message": "Label does not exist"})
        issue_labels.discard(name)
        return JSONResponse(status_code=200, content=[{"name": n} for n in sorted(issue_labels)])

    @app.get("/repos/{owner}/{repo}/issues")
    def list_issues(
        owner: str, repo: str, request: Request, labels: str | None = None, per_page: int = 30, page: int = 1
    ) -> JSONResponse:
        if (forbidden := _forbidden_if_armed()) is not None:
            return forbidden
        repo_key = f"{owner}/{repo}"
        wanted = set(labels.split(",")) if labels else None
        issue_labels_map = state["issue_labels"]
        pr_numbers = state["pr_numbers"]
        numbers = sorted(
            int(key.rpartition("#")[2])
            for key, names in issue_labels_map.items()
            if key.startswith(f"{repo_key}#") and (wanted is None or wanted <= names)
        )
        start = (page - 1) * per_page
        page_numbers = numbers[start : start + per_page]
        items: list[dict[str, object]] = []
        for n in page_numbers:
            item: dict[str, object] = {
                "number": n,
                "labels": [{"name": name} for name in sorted(issue_labels_map.get(f"{repo_key}#{n}", set()))],
            }
            if n in pr_numbers:
                item["pull_request"] = {"url": f"http://forge/{repo_key}/pulls/{n}"}
            items.append(item)
        headers: dict[str, str] = {}
        if start + per_page < len(numbers):
            next_url = str(request.url.include_query_params(page=page + 1))
            headers["Link"] = f'<{next_url}>; rel="next"'
        return JSONResponse(status_code=200, content=items, headers=headers)

    # Tests flip PR fate (e.g. close-without-merge) through the state the client carries.
    return ForgeDouble(app, state)


def forge_state(double: ForgeDouble) -> ForgeState:
    """Typed accessor for a :func:`github_double`'s mutable state — a test
    seeds/reads ``issue_labels``/``repo_labels``/``pr_numbers``/``forbidden``/
    ``label_add_forbidden`` directly."""
    return double.forge_state


def _string_keyed(value: object) -> TypeIs[dict[str, object]]:
    """Whether ``value`` is a decoded JSON object — a dict whose every key is a string."""
    return _object_iterable(value) and isinstance(value, dict) and all(isinstance(key, str) for key in value)


def _object_iterable(value: object) -> TypeIs[Iterable[object]]:
    return isinstance(value, Iterable)


def _object_list(value: object) -> TypeIs[list[object]]:
    """Whether ``value`` is a decoded JSON array."""
    return isinstance(value, list)


def runner_token(runner_id: str) -> str:
    """The bearer token a test runner holds — derived from its id, so a second hub built over the
    same store, or a second client, recomputes it instead of sharing state."""
    return f"test-token-{runner_id}"


#: What a seeded runner declares unless a test names its own: the claude default a live runner reports.
SEEDED_CAPABILITIES = (RunnerCapability("claude", default=True),)


def seed_runner(
    target: HubHarness | TenantHarness,
    runner_id: str,
    *,
    name: str | None = None,
    workspace_id: str = "w1",
    token: str | None = None,
    capabilities: tuple[RunnerCapability, ...] = SEEDED_CAPABILITIES,
    register: bool = True,
    projects: tuple[str, ...] | None = None,
) -> str:
    """Add ``runner_id`` at the hub as ``hub runner add`` does, but under a chosen id and holding
    ``token`` (default :func:`runner_token`), and — with ``register`` — record its first registration
    so it is connected; returns the plaintext token. ``register=False`` leaves it added but never
    connected. A runner the hub already holds is left as is, except that ``register`` connects one
    that never has. It serves ``projects``, each an id or slug, and the tenant's ``default`` project
    when ``None``, whatever other projects the tenant holds."""
    return seed_runner_in(
        target.process,
        target.tenant,
        runner_id,
        name=name,
        workspace_id=workspace_id,
        token=token,
        capabilities=capabilities,
        register=register,
        projects=projects,
    )


def seed_runner_in(
    process: HubProcess,
    tenant: TenantId,
    runner_id: str,
    *,
    name: str | None = None,
    workspace_id: str = "w1",
    token: str | None = None,
    capabilities: tuple[RunnerCapability, ...] = SEEDED_CAPABILITIES,
    register: bool = True,
    projects: tuple[str, ...] | None = None,
) -> str:
    """:func:`seed_runner` in ``tenant`` of ``process`` — a tenant no harness drives, or a hub app's only one."""
    scope = StoreScope(tenant)
    registry = process.tenants.resolve(scope, IReadRunnerRegistry)
    assert isinstance(registry, RunnerRegistryStore), "seeding writes through the hub's own registry store"
    plaintext = token or runner_token(runner_id)
    token_hash = TokenHash(plaintext).hex
    present = registry.get_runner(runner_id)
    if present is None:
        declared = (DEFAULT_PROJECT_SLUG,) if projects is None else projects
        served = resolve_served(declared, BulkProjectResolver(process.tenants.resolve(scope, IReadProjectRepository)))
        at = process.tenants.resolve(scope, IClock).now()
        registry.add(RunnerAddition(runner_id, name or runner_id, token_hash, at=at, by="test", served=served))
    if register and (present is None or present.never_connected()):
        registration = registry.get_runner(runner_id)
        assert registration is not None
        fleet = process.tenants.resolve(scope, FleetService)
        fleet.register(registration, workspace_id, capabilities=capabilities)
    return plaintext


def added_runner(target: HubHarness | TenantHarness, runner_id: str) -> RunnerRegistration:
    """The registration the hub holds for ``runner_id`` — what an edge resolves before handing a
    runner to the fleet service; fails the test when the hub never added it."""
    registration = target.default_adapter(IReadRunnerRegistry).get_runner(runner_id)
    assert registration is not None, f"runner {runner_id} has not been added"
    return registration


_FLEET_PREFIX = "/api/fleet/"
_FLEET_RUNNERS_PREFIX = "/api/fleet/runners/"


class RunnerFleetClient(TestClient):
    """The hub harness's client: a call under ``/api/fleet/`` that carries no ``Authorization`` header presents
    the bearer token (:func:`runner_token`) of the runner it names, adding that runner, never connected, when the
    hub does not hold it, and registers a never-connected claimant before a claim unless ``register_claimants=False``.
    A test pinning a tokenless refusal uses a plain ``TestClient``.

    Runner ids are unique across the hub, so a client serving a tenant other than the default one carries a
    ``runner_prefix``: its default runner is the prefixed ``default_runner_id``, and it refuses to add a runner whose
    id lacks the prefix rather than collide with another tenant's."""

    def __init__(
        self,
        app: FastAPI,
        *,
        process: HubProcess,
        tenant: TenantId,
        default_runner_id: str = "r1",
        register_claimants: bool = True,
        runner_prefix: str = "",
    ) -> None:
        super().__init__(app)
        self.default_runner_id = f"{runner_prefix}{default_runner_id}"
        self._runner_prefix = runner_prefix
        self._process = process
        self._tenant = tenant
        self._register_claimants = register_claimants
        self._seeding = threading.Lock()
        # Ids this client has seen present (or connected): neither condition is ever undone, so a
        # repeat call reads nothing extra and a statement-counting test sees only the route's reads.
        self._present: set[str] = set()
        self._connected: set[str] = set()

    def request(self, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        path = httpx2.URL(str(url)).path
        headers = httpx2.Headers(kwargs.get("headers"))
        if path.startswith(_FLEET_PREFIX) and "authorization" not in headers and "authorization" not in self.headers:
            runner_id = self._caller(str(url), path, kwargs)
            claim = method.upper() == "POST" and path == "/api/fleet/routes"
            self._seed(runner_id, kwargs.get("json"), connect=claim and self._register_claimants)
            headers["Authorization"] = f"Bearer {runner_token(runner_id)}"
            kwargs["headers"] = headers
        return super().request(method, url, *args, **kwargs)

    def _caller(self, url: str, path: str, kwargs: Mapping[str, Any]) -> str:
        body: object = kwargs.get("json")
        if _string_keyed(body) and isinstance(runner_id := body.get("runner_id"), str):
            return runner_id
        if path.startswith(_FLEET_RUNNERS_PREFIX):
            return path.removeprefix(_FLEET_RUNNERS_PREFIX).split("/", 1)[0]
        query = httpx2.URL(url).params.get("runner_id") or httpx2.QueryParams(kwargs.get("params")).get("runner_id")
        return query or self.default_runner_id

    def _seed(self, runner_id: str, body: object, *, connect: bool) -> None:
        known = self._connected if connect else self._present
        if runner_id in known:
            return
        assert runner_id.startswith(self._runner_prefix), (
            f"runner ids are unique across the hub: name {runner_id!r} with this tenant's {self._runner_prefix!r} prefix"
        )
        with self._seeding:
            workspace_id = body.get("workspace_id") if _string_keyed(body) else None
            seed_runner_in(
                self._process, self._tenant, runner_id, workspace_id=str(workspace_id or "w1"), register=connect
            )
            self._present.add(runner_id)
            if connect:
                self._connected.add(runner_id)


@dataclass
class HubHarness:
    """A wired hub app plus the collaborators a test drives and asserts against."""

    client: TestClient
    #: The hub's open process container and its tenant scopes — what a request resolves through.
    process: HubProcess
    work_sources: WorkSourceRegistry
    clock: FixedClock
    engine: Engine
    events: EventBroker = field(default_factory=EventBroker)
    #: The wired app, so a test can build a second ``TestClient`` with a different peer
    #: address — the forwarded-header trust tests need a concrete IP peer.
    app: FastAPI | None = None
    #: The boot config the hub was built over — what a test root opening its own process supplies.
    config: HubConfig | None = None
    settings: HubSettingsGraph | None = None
    _driver: FlowDriver | None = field(default=None, repr=False)

    @property
    def tenant(self) -> TenantId:
        """The default tenant — the tenant every one-tenant test is served in."""
        return default_tenant(self.engine)

    @property
    def flow_driver(self) -> FlowDriver:
        """The hub's flow driver, built on first use as the hosted hub builds it — an in-process hub runs none."""
        if self._driver is None:
            self._driver = build_flow_driver(self.process)
        return self._driver

    def take_turns(self, *, ticks: int = 1) -> list[TickResult]:
        """Step the flow driver ``ticks`` times, each tick's turns run to their end before the next — the one way an
        in-process test takes hub steps."""
        return [asyncio.run(self.flow_driver.step()) for _ in range(ticks)]

    def stand_at(self, chunk_id: str, node: str) -> None:
        """Promote a resting chunk and restart it onto ``node``, so it stands there ``delivering`` — how a test puts
        a seeded chunk in line for a hub node's turn."""
        self.promote(chunk_id)
        restarted = self.client.post(f"/api/chunks/{chunk_id}/restart", json={"node": node})
        assert restarted.status_code == 202, restarted.text

    def turn_outcome(self, chunk_id: str) -> str | None:
        """What one driver tick did with ``chunk_id``: its turn's outcome, the choice the tick routed it by when it
        refused the visit at submit, or ``None`` when it did neither."""
        before = self._hub_transitions(chunk_id)
        (result,) = self.take_turns()
        turns = [t.turn.turn_id for t in result.started if t.submission.chunk_id == chunk_id]
        if not turns:
            refused = self._hub_transitions(chunk_id)[len(before) :]
            return refused[0] if refused else None
        (turn_id,) = turns
        with self.engine.connect() as conn:
            return conn.execute(
                hub_scoped(sa.select(schema.hub_turns.c.outcome).where(schema.hub_turns.c.turn_id == turn_id))
            ).scalar_one()

    def _hub_transitions(self, chunk_id: str) -> list[str | None]:
        facts = self.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id)
        return [t.choice_name for t in facts.transitions] if facts is not None else []

    def settle_turns(self, *, limit: int = 20) -> list[TickResult]:
        """Step the flow driver until a tick submits nothing and starts no turn, at most ``limit`` times — every hub
        step a chunk reaches without waiting on a clock taken."""
        results: list[TickResult] = []
        for _ in range(limit):
            result = asyncio.run(self.flow_driver.step())
            results.append(result)
            if not result.started and not result.submitted:
                return results
        raise AssertionError(f"the flow driver did not settle within {limit} ticks")

    @property
    def wired_app(self) -> FastAPI:
        """The wired app, as the :class:`FastAPI` it is — ``client.app`` types it as any ASGI app."""
        assert self.app is not None
        return self.app

    def resolve[T](self, tenant: TenantId, dependency_type: type[T]) -> T:
        """``tenant``'s one ``dependency_type``, resolved through its container scope as a background pass would."""
        return self.process.tenants.resolve(StoreScope(tenant), dependency_type)

    def resolve_hub[T](self, dependency_type: type[T]) -> T:
        """The hub's one process-scoped ``dependency_type``, resolved through its process container."""
        return self.process.resolver.get(dependency_type)

    def default_adapter[T](self, adapter_type: type[T]) -> T:
        """The default tenant's one ``adapter_type``, resolved through its container scope."""
        return self.resolve(default_tenant(self.engine), adapter_type)

    def add_tenant(self, name: str) -> TenantHarness:
        """Add a tenant named ``name`` beside the default one and hand back what a test drives it with: its
        container scope, and a client that names it in ``X-Winter-Tenant`` on every call and seeds runners as
        ``<name>-<id>``. The default tenant stays named; the hub's open-tenant set is refreshed, as tenant
        administration refreshes it."""
        assert self.app is not None
        default_tenant(self.engine)
        tenant = add_tenant(self.engine, name)
        self.resolve_hub(OpenTenants).refresh()
        fleet = self.resolve(tenant, FleetService)
        prefix = f"{name}-"
        client = RunnerFleetClient(self.app, process=self.process, tenant=tenant, runner_prefix=prefix)
        client.headers[TENANT_HEADER] = tenant
        return TenantHarness(
            tenant=tenant, name=name, process=self.process, fleet=fleet, client=client, runner_prefix=prefix
        )

    def promote(self, chunk_id: str) -> None:
        """Promote ``chunk_id`` through the real ``POST /api/chunks/{id}/promote`` path."""
        assert self.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202


@dataclass(frozen=True)
class TenantHarness:
    """A tenant :meth:`HubHarness.add_tenant` added: its id and name, the process its scope opens in, and a client
    acting in it."""

    tenant: TenantId
    name: str
    #: The hub's process container, whose tenant scope this tenant's reads resolve through.
    process: HubProcess
    #: The tenant's one fleet service, which registers its runners.
    fleet: FleetService
    #: Names the tenant on every call; a fleet call's runner is seeded in this tenant under :attr:`runner_prefix`.
    client: RunnerFleetClient
    runner_prefix: str

    def runner_id(self, local: str) -> str:
        """The hub-unique id this tenant's runner ``local`` is seeded under."""
        return f"{self.runner_prefix}{local}"

    def resolve_hub[T](self, dependency_type: type[T]) -> T:
        """The hub's one process-scoped ``dependency_type``, resolved through its process container."""
        return self.process.resolver.get(dependency_type)

    def default_adapter[T](self, adapter_type: type[T]) -> T:
        """This tenant's one ``adapter_type``, resolved through its container scope."""
        return self.process.tenants.resolve(StoreScope(self.tenant), adapter_type)


def only_tenant(app: FastAPI) -> TenantId:
    """A wired ``app``'s only open tenant."""
    tenant = app.state.hub_process.resolver.get(OpenTenants).only()
    assert tenant is not None, "the app must serve exactly one open tenant"
    return tenant


def tenant_adapter_of[T](app: FastAPI, adapter_type: type[T]) -> T:
    """A wired ``app``'s only open tenant's one ``adapter_type``, resolved through its container scope."""
    return app.state.hub_process.tenants.resolve(StoreScope(only_tenant(app)), adapter_type)


def tenant_fleet_of(app: FastAPI) -> FleetService:
    """The fleet service of a wired ``app``'s only open tenant, resolved through its container scope."""
    return tenant_adapter_of(app, FleetService)


@dataclass(frozen=True)
class _OverridingResolver:
    """A request scope's resolver that answers each overridden key with its stand-in, and every other key as the
    request scope does."""

    inner: Resolver
    overrides: Mapping[Any, object]

    def get(self, dependency_type: Any, component: str | None = "") -> Any:
        if dependency_type in self.overrides:
            return self.overrides[dependency_type]
        return self.inner.get(dependency_type, component)


@dataclass(frozen=True)
class _OverriddenChild:
    """A request scope whose resolver answers the overridden keys with their stand-ins."""

    child: OwnedChild
    resolver: _OverridingResolver

    @property
    def lifetime(self) -> Lifetime:
        return self.child.lifetime

    @property
    def owner(self) -> str:
        return self.child.owner

    def close(self, exception: BaseException | None = None) -> None:
        self.child.close(exception)


@dataclass(frozen=True)
class _OverriddenOpener:
    """Opens the hub's narrowed reads with each chunk port whose type is overridden answered by its stand-in."""

    inner: INarrowedReadsOpener
    overrides: Mapping[Any, object]

    def open(self, projects: AllProjects | frozenset[str], *, tenant_view: bool) -> NarrowedReads:
        reads = self.inner.open(projects, tenant_view=tenant_view)
        types = get_type_hints(NarrowedChunkPorts)
        ports: dict[str, Any] = {name: self.overrides[port] for name, port in types.items() if port in self.overrides}
        return replace(reads, chunk_views=replace(reads.chunk_views, **ports))


def resolve_default_tenant_with(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, overrides: Mapping[Any, object]
) -> None:
    """Resolve each of ``overrides``' keys, in every request the default tenant admits, to its stand-in — a test's
    counting double for a seam a route names, or one its request's narrowed chunk views read through; every other key
    resolves as the container resolves it."""
    if INarrowedReadsOpener not in overrides:
        opener = _OverriddenOpener(hub.default_adapter(INarrowedReadsOpener), overrides)
        overrides = {**overrides, INarrowedReadsOpener: opener}
    tenants = hub.process.tenants
    default = default_tenant(hub.engine)
    opened = tenants.request

    def request(scope: StoreScope, values: ScopeValues) -> OwnedChild:
        child = opened(scope, values)
        if scope.tenant != default:
            return child
        return _OverriddenChild(child, _OverridingResolver(child.resolver, overrides))

    monkeypatch.setattr(tenants, "request", request)


def rebuilt_default_service[T](hub: HubHarness, service: type[T], **replacements: object) -> T:
    """The default tenant's ``service`` built afresh from its container resolutions, with the named constructor
    arguments replaced — how a test puts a double beneath a service whose ports are private to it."""
    parameters = inspect.signature(service, eval_str=True).parameters
    unknown = replacements.keys() - parameters.keys()
    assert not unknown, f"{service.__name__} takes no {sorted(unknown)}"
    return service(
        **{
            name: replacements[name] if name in replacements else hub.default_adapter(parameter.annotation)
            for name, parameter in parameters.items()
        }
    )


_hub_prototype_lock = threading.Lock()
_hub_prototype_tmp: tempfile.TemporaryDirectory[str] | None = None
_hub_prototype_db: Path | None = None


def hub_migration_prototype() -> Path:
    """A hub store migrated to head exactly once per process; ``build_hub`` copies this
    file rather than re-running all ~89 hub revisions on every call.

    Safe to share across every ``build_hub`` call regardless of the ``HubConfig`` a test
    passes: the migration tree branches on nothing but its own code, never on a config
    field. Lives under its own per-process temp dir, cleaned up by
    :class:`tempfile.TemporaryDirectory`'s own finalizer."""
    global _hub_prototype_tmp, _hub_prototype_db
    with _hub_prototype_lock:
        if _hub_prototype_db is None:
            _hub_prototype_tmp = tempfile.TemporaryDirectory(prefix="blizzard-hub-migration-proto-")
            root = Path(_hub_prototype_tmp.name)
            db_url = f"sqlite:///{root / 'hub.db'}"
            with engine_lifecycle.prototype():
                Migrations(HubConfig(root=root, db_url=db_url), MIGRATION_CLOCK).runner.upgrade("head")
                checkpoint_sqlite(db_url)
            _hub_prototype_db = root / "hub.db"
        return _hub_prototype_db


def migrated_hub_at(db_url: str) -> None:
    """Lay a head-migrated hub store at the URL's sqlite file unless it already exists."""
    path = Path(make_url(db_url).database or "")
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(hub_migration_prototype(), path)


def checkpoint_sqlite(db_url: str) -> None:
    """Flush a sqlite file's WAL back into itself and drop the connection — a bare copy
    of the ``.db`` file is only a complete store once no ``-wal``/``-shm`` sidecar is
    load-bearing."""
    engine = create_engine_from_url(db_url)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        engine.dispose()


@dataclass(frozen=True)
class RepositorySeed:
    """A repository a test seeds on the forge holding ``api_base``, made when no forge holds it, acting with the
    ``github.token`` credential reading ``secret_name`` there."""

    api_base: str
    owner: str
    repo: str
    base_branch: str
    secret_name: str
    landing_policy: LandingPolicy = DEFAULT_LANDING_POLICY

    def draft(self) -> RepositoryDraft:
        return RepositoryDraft(self.owner, self.repo, self.base_branch, self.landing_policy)


#: The address every fixture forge record serves.
FIXTURE_FORGE_URL = "http://forge.fixture"


def seed_forge(engine: Engine, api_base: str = FIXTURE_FORGE_URL) -> ForgeId:
    """The id of the forge holding ``api_base`` — made, slugged and named from its origin, when none does."""
    forges = ForgeRecordStore(hub_store_connections(engine))
    origin = canonical_origin(api_base)
    held = forges.get_by_api_base(origin)
    if held is not None:
        return held.forge_id
    taken = {forge.slug for forge in forges.list_all(include_retired=True)}
    record, change = forge_for_origin(origin, None, taken, OP, at=datetime(2026, 7, 12, tzinfo=UTC))
    return forges.create(record, change=change).forge_id


#: The repository every hub built without an explicit ``repositories`` carries — the ``acme/widget``
#: the component tier's commits name — so a deliver node resolves them.
DEFAULT_FIXTURE_REPOSITORIES = (
    RepositorySeed(
        api_base=FIXTURE_FORGE_URL,
        owner="acme",
        repo="widget",
        base_branch="main",
        secret_name="fixture-forge-token",
    ),
)


def seed_repositories(
    engine: Engine, repositories: Sequence[RepositorySeed], *, tmp_path: Path, link: bool = True
) -> None:
    """Write ``repositories`` and the secret they name straight into the store, as an operator's
    ``blizzard hub repo create`` would, and link each to the tenant's only project unless ``link`` is false —
    a no-op for none, and for a store an earlier build already seeded."""
    if not repositories:
        return
    authoring = config_authoring(
        engine,
        keys=hub_key_provider({}, data_dir=tmp_path / DATA_DIRNAME),
        clock=FixedClock(datetime(2026, 7, 12, tzinfo=UTC)),
    )
    forges = ForgeRecordStore(hub_store_connections(engine))
    for fields in repositories:
        name = f"{fields.owner}-{fields.repo}"
        existing = RepositoryRecordStore(hub_store_connections(engine)).resolve(name)
        held = None if existing is None else forges.get(existing.fields.forge_id)
        if held is not None and held.fields.api_base == canonical_origin(fields.api_base):
            continue
        if existing is not None:  # the same owner/repo on another forge is a record of its own
            name = f"{name}-{re.sub('[^a-z0-9]+', '-', urlparse(fields.api_base).netloc.lower()).strip('-')}"
            if RepositoryRecordStore(hub_store_connections(engine)).resolve(name) is not None:
                continue
        forge = forges.get(seed_forge(engine, fields.api_base))
        assert forge is not None
        credential = seed_token_credential(engine, authoring, forge.forge_id, fields.secret_name)
        authoring.create_repository_naming(
            name,
            None,
            fields.draft(),
            ForgeChoice(forge=forge.forge_id, named=forge),
            OP,
            credential=CredentialChoice(credential=credential.credential_id, named=credential),
        )
        if link:
            link_project(engine, repository=name)


def seed_token_credential(
    engine: Engine, authoring: ConfigAuthoring, forge_id: ForgeId, secret_name: str
) -> ConfiguredCredential:
    """The ``github.token`` credential reading ``secret_name`` on ``forge_id`` — created, with the secret, when none
    acts as that authority — slugged as the legacy import slugs one."""
    with contextlib.suppress(SecretAlreadyExists):
        authoring.create_secret(SecretName.parse(secret_name), "fixture-token", OP)
    credentials = CredentialRecordStore(hub_store_connections(engine))
    held = held_token_credential(forge_id, secret_name, credentials.list_all(include_retired=True))
    if held is not None:
        return held
    slug = new_credential_slug(secret_name, credentials.held_slugs())
    return authoring.create_credential(token_credential_draft(forge_id, secret_name, slug=slug), OP)


def seed_fake_work_sources(engine: Engine, names: Iterable[str], *, tmp_path: Path, link: bool = True) -> None:
    """Store a configured work source for each of ``names`` — the record an operator's ``blizzard hub source
    create`` writes, on a locator of its own — and, with ``link``, link it to the tenant's only project, so an
    ingest from the fake registry's source of that name resolves a project. A no-op for a name already stored.

    Each record's id is its name, not a minted ``wsrc_`` id: a fake source's pointers carry its name as their
    ``source``, and that must be the stored source's key for the links, labels and invariants that read it."""
    stores = WorkSourceRecordStore(hub_store_connections(engine))
    at = datetime(2026, 7, 12, tzinfo=UTC)
    authoring = config_authoring(
        engine,
        keys=hub_key_provider({}, data_dir=tmp_path / DATA_DIRNAME),
        clock=FixedClock(datetime(2026, 7, 12, tzinfo=UTC)),
    )
    for name in names:
        if stores.resolve(name) is not None:
            continue
        forge_id = seed_forge(engine)
        credential = seed_token_credential(engine, authoring, forge_id, FIXTURE_FORGE_SECRET)
        fields = WorkSourceFields(
            provider="github",
            locator=f"fixture/{name}",
            forge_id=forge_id,
            annotate=False,
            credential_id=credential.credential_id,
        )
        record, change = ConfiguredWorkSource.new(name, None, fields, OP, at=at, work_source_id=WorkSourceId(name))
        with keyed_unit(engine, sorted(record.locks())) as unit:
            stores.create(record, change=change, transaction=unit)
        if link:
            link_project(engine, source=name)


def _caps_config(caps: TranscriptCaps | None) -> TranscriptCapsConfig:
    """``caps`` as the boot config's ``[transcripts]`` overrides; ``None`` overrides nothing."""
    if caps is None:
        return TranscriptCapsConfig()
    return TranscriptCapsConfig(
        record_max_bytes=caps.record_max_bytes,
        chunk_budget_max_bytes=caps.chunk_budget_max_bytes,
        runner_daily_rate_max_bytes=caps.runner_daily_rate_max_bytes,
    )


def build_hub(
    tmp_path: Path,
    *,
    migrated_engine: Engine | None = None,
    work_sources: dict[str, FakeWorkSource] | None = None,
    link: bool = True,
    repositories: Sequence[RepositorySeed] | None = None,
    public_url: str | None = None,
    route_token_mode: str = ROUTE_TOKEN_WARN,
    produces_mode: str = PRODUCES_WARN,
    follow_latest: bool = False,
    auth_mode: str = AUTH_MODE_NONE,
    superuser: str | None = None,
    login_throttle: LoginThrottleConfig = LoginThrottleConfig(),
    session_max_age_seconds: int = AuthConfig().session_max_age_seconds,
    oauth_providers: dict[str, IOAuthProvider] | None = None,
    trusted_proxies: Sequence[str] = (),
    transcript_caps: TranscriptCaps | None = None,
    system_artifacts: PackagedSystemArtifacts | None = None,
    graphs: PackagedGraphs = GRAPHS_PACKAGED,
    trace_exporter: ITraceExporter | None = None,
    tracing: TracingConfig | None = None,
    tracing_settings: TracingSettings | None = None,
    egress: EgressConfig | None = None,
    egress_path_key: bytes | None = None,
    auto_register_claimants: bool = True,
    flags: Flags | None = None,
    hub_version: str | None = None,
    version_window: VersionWindow = VERSION_WINDOW,
    actions: HubActions = TEST_HUB_ACTIONS,
    extractors: Sequence[ITurnEventExtractor] | None = None,
    action_pass_seconds: float = DEFAULT_ACTION_PASS_SECONDS,
    action_pass_grace: timedelta = ACTION_PASS_GRACE,
    forges: ForgeRegistryBuild | None = None,
    credential_probes: Mapping[str, ICredentialProbe] | None = None,
    with_settings: bool = False,
    sweeps: SweepModes | None = None,
    overrides: Callable[[RecordingRegistry, OverrideSet], None] | None = None,
    platform_tracing: IPlatformTracing | None = None,
) -> HubHarness:
    """A migrated, fully-wired hub over ``tmp_path`` with fake external seams; ``hub.client`` is a
    :class:`RunnerFleetClient`. ``work_sources=None`` seeds one fake source and ``{}`` none; ``link=False`` leaves
    them unstored and the repositories unlinked. ``forges`` and ``credential_probes`` replace the registered forge
    registry and credential checks; ``graphs`` replaces the packaged graph set; ``with_settings`` supplies the
    settings graph as ``hub host`` does; ``overrides`` adds the test's own replacements to the registered graph's."""
    db_url = str(migrated_engine.url) if migrated_engine is not None else f"sqlite:///{tmp_path / 'hub.db'}"
    config = HubConfig(
        root=tmp_path,
        db_url=db_url,
        route_token_mode=route_token_mode,
        produces_mode=produces_mode,
        follow_latest=follow_latest,
        auth=AuthConfig(
            mode=auth_mode,
            superuser=superuser,
            login_throttle=login_throttle,
            session_max_age_seconds=session_max_age_seconds,
        ),
        trusted_proxies=tuple(trusted_proxies),
        tracing=tracing or TracingConfig(),
        egress=egress or EgressConfig(),
        action_pass_seconds=action_pass_seconds,
        public_url=public_url,
        transcripts=_caps_config(transcript_caps),
        sweeps=sweeps if sweeps is not None else SweepModes(),
    )
    # A second build over the same ``tmp_path`` reopens the store the first one wrote;
    # copying over it would discard that state, so only a fresh directory takes the copy.
    db_path = tmp_path / "hub.db"
    if migrated_engine is not None:
        engine = migrated_engine
    else:
        if db_path.exists():
            Migrations(config, MIGRATION_CLOCK).runner.upgrade("head")
        else:
            shutil.copyfile(hub_migration_prototype(), db_path)
        engine = create_engine_from_url(db_url)
    seed_repositories(
        engine, DEFAULT_FIXTURE_REPOSITORIES if repositories is None else repositories, tmp_path=tmp_path, link=link
    )

    built_sources: dict[str, IWorkSource] = dict(
        work_sources if work_sources is not None else {"default": FakeWorkSource()}
    )
    if link:
        seed_fake_work_sources(engine, built_sources, tmp_path=tmp_path)
    clock = FixedClock(datetime(2026, 7, 13, tzinfo=UTC))
    editors: dict[str, IWorkEditor] = {}
    # The built-in `hub` source is seated as a source, an editor and a closer unconditionally,
    # mirroring `WorkSourceEntry.registry`'s production wiring.
    closers: dict[str, IWorkCloser] = {}
    connections = connections_for_engine(engine)
    settings = (
        build_hub_settings(
            connections,
            clock,
            HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {}),
        )
        if with_settings
        else None
    )
    default = StoreScope(default_tenant(engine))

    def tenant_work_sources(
        scope: StoreScope,
        items: IReadWorkItemRepository,
        edits: WorkItemEditService,
        users: IReadUserRepository,
        resolution: GardenProposalDeliveryResolution,
    ) -> IWorkSourceRegistry:
        # The default tenant reads the fakes; any other tenant holds only its own built-in source.
        if scope == default:
            return work_source_registry
        source = HubWorkSource(items, edits, users, resolution)
        named = {RESERVED_HUB_SOURCE_NAME: source}
        return WorkSourceRegistry(dict(named), closers=dict(named), editors=dict(named))

    def replacements(registry: RecordingRegistry) -> OverrideSet:
        replaced = replaced_adapters(
            registry,
            probes=credential_probes,
            forges=forges,
            work_sources=tenant_work_sources,
            oauth_providers=OAuthProviderRegistry(oauth_providers) if oauth_providers is not None else None,
            action_pass_grace=action_pass_grace,
            extractors=extractors,
            flags=flags or HUB_FLAGS,
        )
        if overrides is not None:
            overrides(registry, replaced)
        return replaced

    process = overridden_core(
        connections,
        clock=clock,
        system_artifacts=system_artifacts or SYSTEM_ARTIFACTS_PACKAGED,
        graphs=graphs,
        config=config,
        platform_tracing=platform_tracing or DisabledPlatformTracing(),
        actions=actions,
        settings=settings,
        versions=HubVersionWindow(hub_version or __version__, version_window),
        trace_exporter=trace_exporter,
        tracing=tracing_settings,
        egress=egress_boot(config.egress, EgressPathKey(egress_path_key)),
        overrides=replacements,
    )
    default_scope = process.tenants.open(default).resolver
    hub_source = HubWorkSource(
        default_scope.get(WorkItemStore),
        default_scope.get(WorkItemEditService),
        process.resolver.get(IReadUserRepository),
        default_scope.get(GardenProposalDeliveryResolution),
    )
    built_sources[RESERVED_HUB_SOURCE_NAME] = hub_source
    editors[RESERVED_HUB_SOURCE_NAME] = hub_source
    closers[RESERVED_HUB_SOURCE_NAME] = hub_source
    work_source_registry = WorkSourceRegistry(built_sources, closers=closers, editors=editors)

    process.resolver.get(OpenTenants).refresh()
    app = create_hub_app(config, process=process, platform_tracing=platform_tracing)
    client = RunnerFleetClient(app, process=process, tenant=default.tenant, register_claimants=auto_register_claimants)
    # Warm FastAPI's per-router route-resolution cache: it lazily caches routes on first
    # use, which is thread-unsafe under the component tier's OS-thread races.
    # POST avoids reading the SPA fallback when built static assets are present.
    client.post("/api/_route_cache_warm")
    return HubHarness(
        client=client,
        process=process,
        work_sources=work_source_registry,
        clock=clock,
        engine=engine,
        events=process.tenants.resolve(default, EventBroker),
        app=app,
        config=config,
        settings=settings,
    )


#: The one secret every records-seeded fixture source names — no fixture forge checks a token.
FIXTURE_FORGE_SECRET = "fixture-forge-token"


#: A loaded xdist worker can stall a contended writer past the store's lock wait; no test asserts on that latency.
_TEST_SQLITE_BUSY_TIMEOUT_MS = 60000


def with_test_lock_wait(hub: HubHarness) -> None:
    """Give ``hub``'s SQLite connections a test-scale lock wait; registered after the store's own connect-time
    pragmas, so it overrides their ``busy_timeout``, and the pool is disposed so every connection picks it up."""

    def _set_busy_timeout(dbapi_connection: Any, connection_record: object) -> None:
        dbapi_connection.execute(f"PRAGMA busy_timeout={_TEST_SQLITE_BUSY_TIMEOUT_MS}")

    event.listen(hub.engine, "connect", _set_busy_timeout)
    hub.engine.dispose()


#: A work-source or repository record body, as a running hub's own API takes it.
type RecordBody = dict[str, Any]


def ensure_fixture_forge(hub: httpx2.Client, api_base: str) -> str:
    """The slug of ``hub``'s forge holding ``api_base`` — created, slugged and named from its origin, when none does."""
    origin = canonical_origin(api_base)
    listed = hub.get("/api/forges", params={"include_retired": "true"})
    assert listed.status_code == 200, listed.text
    forges = listed.json()["forges"]
    held = next((forge["slug"] for forge in forges if forge["api_base"] == origin), None)
    if held is not None:
        return held
    slug, name = origin_identity(origin, None)
    slug = suffixed_slug(slug, {forge["slug"] for forge in forges})
    created = hub.post("/api/forges", json={"slug": slug, "name": name, "kind": "github", "api_base": origin})
    assert created.status_code == 201, created.text
    return slug


def fixture_credential(forge: str) -> str:
    """The slug of the ``github.token`` credential reading :data:`FIXTURE_FORGE_SECRET` on the fixture forge ``forge``
    names, which :func:`ensure_fixture_credential` creates."""
    return f"{forge}-token"


def fixture_work_source(slug: str, locator: str, forge: str, *, annotate: bool = False) -> RecordBody:
    """A GitHub-shaped source body on the fixture forge ``forge`` names, acting with its :func:`fixture_credential`."""
    return {
        "slug": slug,
        "provider": "github",
        "locator": locator,
        "forge": forge,
        "annotate": annotate,
        "credential": fixture_credential(forge),
    }


def ensure_fixture_secret(hub: httpx2.Client) -> None:
    """Create :data:`FIXTURE_FORGE_SECRET` unless an earlier seeding already did."""
    secret = hub.post("/api/secrets", json={"name": FIXTURE_FORGE_SECRET, "value": "fixture-token"})
    assert secret.status_code in (201, 409), secret.text


def ensure_fixture_credential(hub: httpx2.Client, forge: str) -> str:
    """Create the fixture forge ``forge``'s :func:`fixture_credential`, and the secret it reads, unless an earlier
    seeding already holds a ``github.token`` credential reading that secret on ``forge``; the slug of the one it acts
    as."""
    ensure_fixture_secret(hub)
    slug = fixture_credential(forge)
    body = {"slug": slug, "forge": forge, "binding": "github.token", "secret": FIXTURE_FORGE_SECRET}
    created = hub.post("/api/credentials", json=body)
    if created.status_code == 201:
        return slug
    assert created.status_code == 409, created.text
    listed = hub.get("/api/credentials", params={"include_retired": True})
    assert listed.status_code == 200, listed.text
    held = [
        row["slug"]
        for row in listed.json()["credentials"]
        if forge in (row["forge_slug"], row["forge_id"])
        and row["binding"] == "github.token"
        and row["secret_name"] == FIXTURE_FORGE_SECRET
    ]
    assert held, created.text
    return held[0]


def fixture_repository(name: str, forge: str, *, owner: str, base_branch: str = "main") -> RecordBody:
    """A repository record body on the fixture forge ``forge`` names, acting with its :func:`fixture_credential`."""
    return {
        "slug": name,
        "forge": forge,
        "owner": owner,
        "repo": name,
        "base_branch": base_branch,
        "credential": fixture_credential(forge),
    }


def fixture_repositories(sources: Sequence[RecordBody], forge: str) -> list[RecordBody]:
    """One repository record per source's ``owner/repo`` locator, on ``forge``'s ``main``."""
    return [
        fixture_repository(source["locator"].rpartition("/")[2], forge, owner=source["locator"].partition("/")[0])
        for source in sources
    ]


def create_repositories(
    hub: httpx2.Client, repositories: Sequence[RecordBody], *, project: str | None = "default"
) -> None:
    """Create repository ``repositories`` — and the fixture credential each names — through a running hub's own
    API and link each to ``project`` (a slug; ``None`` links none), so a deliver node of that project's
    chunks resolves their commits against them."""
    for forge in sorted({repository["forge"] for repository in repositories}):
        ensure_fixture_credential(hub, forge)
    for repository in repositories:
        created = hub.post("/api/repositories", json=repository)
        assert created.status_code == 201, created.text
        if project is not None:
            linked = hub.put(f"/api/projects/{project}/repository-links/{repository['slug']}")
            assert linked.status_code == 200, linked.text


def create_work_sources(hub: httpx2.Client, sources: Sequence[RecordBody]) -> None:
    """Create ``sources``, and the fixture credential each names, through a running hub's own API, each linked to the
    hub's only project.

    Every upper-tier fixture that stands a real hub up and then ingests seeds its sources
    through this once the hub answers, or its own ingests fail."""
    if not sources:
        return
    for forge in sorted({source["forge"] for source in sources}):
        ensure_fixture_credential(hub, forge)
    projects = hub.get("/api/projects")
    assert projects.status_code == 200, projects.text
    (project,) = projects.json()["projects"]
    for source in sources:
        created = hub.post("/api/work-sources", json=source)
        assert created.status_code == 201, created.text
        linked = hub.put(f"/api/projects/{project['project_id']}/source-links/{source['slug']}")
        assert linked.status_code == 200, linked.text


def write_mock_harness_credentials(runner_dir: Path) -> tuple[str, str]:
    """Fixture-controlled, always-valid credential files for the harness-health probes
    — neither mock CLI is a real, logged-in provider, so a runner driven
    against them needs its own disposable stand-ins rather than reading whatever (if
    anything) sits at each probe's real-credential-store default on this machine.
    Returns ``(claude_code_credentials_path, opencode_auth_path)``."""
    claude_credentials = runner_dir / "mock-claude-credentials.json"
    claude_credentials.write_text(json.dumps({"claudeAiOauth": {"accessToken": "mock-token"}}))
    opencode_auth = runner_dir / "mock-opencode-auth.json"
    opencode_auth.write_text(json.dumps({"anthropic": {"type": "oauth"}}))
    return str(claude_credentials), str(opencode_auth)


def spawn_daemon(
    args: Sequence[str], *, log: Path, env: Mapping[str, str] | None = None, start_new_session: bool = False
) -> subprocess.Popen[str]:
    """Spawn with merged output to a file, releasing the parent's handle even on failure."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", buffering=1) as sink:
        return subprocess.Popen(
            args, env=env, stdout=sink, stderr=subprocess.STDOUT, text=True, start_new_session=start_new_session
        )


def read_daemon_log(path: Path | None) -> str:
    """A spawned daemon's log text, or a legible stand-in — the early-exit diagnostic.

    Total by design: a daemon that died before its log file existed must still produce a
    message naming what happened, so a missing/unreadable file degrades to a note rather
    than masking the failure with an :class:`OSError` of its own."""
    if path is None:
        return "<no log file>"
    try:
        return path.read_text()
    except OSError as exc:  # pragma: no cover - defensive, see docstring
        return f"<log {path} unreadable: {exc}>"


@functools.lru_cache(maxsize=1)
def shared_daemon_log_dir() -> Path:
    """The per-process fallback log directory for daemons spawned with no runtime dir.

    The mock fleet's daemons own no runtime directory to put a log beside, and threading
    one through their ~40 call sites buys nothing a single well-named directory does not.
    Created once per pytest process and reused."""
    return Path(tempfile.mkdtemp(prefix="blizzard-daemon-logs-"))


#: The file a spawned daemon publishes its URL to (``--listening-file``), beside its runtime.
LISTENING_FILE = "listening"


def port_of(url: str) -> int:
    """The port of an ``http://HOST:PORT`` URL."""
    port = urlparse(url).port
    assert port is not None, f"{url!r} names no port"
    return port


def url_of(client: httpx2.Client) -> str:
    """The ``http://HOST:PORT`` URL a client addresses, without the trailing slash its ``base_url`` carries."""
    return str(client.base_url).rstrip("/")


def _pinned(listening_file: Path) -> Path:
    """Where a pinned start records its port, so a start that dies before publishing keeps the pin."""
    return listening_file.with_name(f"{listening_file.name}.port")


def published_port(listening_file: Path) -> int:
    """The port the daemon last held — published to ``listening_file``, or pinned by a start that died before
    publishing — else ``0``.

    A restart passes it as ``--port`` so the daemon comes back where its peers already address it;
    a first start passes ``0`` and lets the kernel pick."""
    if listening_file.is_file():
        return port_of(listening_file.read_text().strip())
    pinned = _pinned(listening_file)
    return int(pinned.read_text()) if pinned.is_file() else 0


def listening_args(listening_file: Path, port: int) -> list[str]:
    """The ``--port``/``--listening-file`` pair a daemon start passes, with any stale file removed first.

    The daemon never removes its file on stop, so a start that kept it would read the former URL
    as this start's readiness. A pinned ``port`` is recorded first, for :func:`published_port`."""
    if port:
        _pinned(listening_file).write_text(str(port))
    else:
        _pinned(listening_file).unlink(missing_ok=True)
    listening_file.unlink(missing_ok=True)
    return ["--port", str(port), "--listening-file", str(listening_file)]


def await_listening_url(
    proc: subprocess.Popen[str], listening_file: Path, *, log: Path | None = None, timeout: float = 40.0
) -> str:
    """Block until the daemon publishes its URL to ``listening_file``; return it, or fail naming why.

    The file appears only once the daemon serves, so a startup failure surfaces as the process
    exiting — reported with ``log``'s tail and the exit code."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if listening_file.is_file():
            return listening_file.read_text().strip()
        if proc.poll() is not None:
            raise AssertionError(f"process exited early ({proc.returncode}):\n{read_daemon_log(log)}")
        time.sleep(0.05)
    raise AssertionError(f"process did not publish {listening_file} within {timeout}s:\n{read_daemon_log(log)}")


def bound_socket() -> socket.socket:
    """A localhost TCP socket bound to a kernel-picked port and held — the caller owns and closes it.

    An in-process server takes it as uvicorn's ``sockets=``, so the port is the server's from the
    bind on and no other process can be handed it in between."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock


@contextmanager
def refused_address() -> Generator[str]:
    """An ``http://127.0.0.1:PORT`` URL nothing listens on, for as long as the block runs.

    The port stays bound without listening, so a connect is refused and no daemon can take it."""
    with bound_socket() as sock:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"


class RouteClaimReply(TypedDict):
    """POST /api/fleet/routes' decoded 201 body (``RouteClaimResponse``)."""

    chunk_id: str
    runner_id: str
    workspace_id: str
    environment_ids: list[str]
    envelope: dict[str, object]
    route_token: str


class FactAck(TypedDict):
    """POST /api/fleet/events' decoded ack (``RunnerFactAck``)."""

    runner_id: str
    high_water: int
    applied: list[int]
    already_applied: list[int]
    rejected: list[int]
    route_ended: list[int]


def parse_sse_frames(text: str) -> list[dict[str, str]]:
    """Parse an ``text/event-stream`` payload into ``[{id, event, data}]`` dicts.

    Reserved comment lines (``:``-prefixed) and keepalives are skipped; a blank line
    terminates one frame.
    """
    events: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith(":"):
            continue  # a comment (reserved / keepalive)
        if line.startswith("id:"):
            current["id"] = line[3:].strip()
        elif line.startswith("event:"):
            current["event"] = line[6:].strip()
        elif line.startswith("data:"):
            current["data"] = line[5:].strip()
        elif line == "" and "event" in current:
            events.append(current)
            current = {}
    if "event" in current:
        events.append(current)
    return events


async def drain_stream(broker: EventBroker, *, last_event_id: int = 0) -> list[dict[str, str]]:
    """Read the SSE endpoint's own generator to the end of its replay tail (a real stream read).

    Starlette's ``TestClient`` buffers a whole response body, so it cannot consume an
    infinite live stream incrementally. Instead this drives the route's async generator
    directly with a request that reports itself disconnected, emitting the replay tail."""
    from starlette.types import Message

    from winter_fleet.hub.api.events import RESERVED_COMMENT, Cursor, Stream

    async def _disconnected() -> Message:
        return {"type": "http.disconnect"}

    chunks: list[bytes] = []
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""}, _disconnected)
    stream = Stream(broker, request, Cursor(last_event_id), RESERVED_COMMENT)
    async for chunk in stream.frames():
        chunks.append(chunk)
    return parse_sse_frames(b"".join(chunks).decode())


def emitted_events(hub: HubHarness, *, since: int = 0) -> list[dict[str, str]]:
    """The typed events the hub published after ``since`` — the broker's replay tail.

    Asserting on it asserts SSE emission without the buffering-transport limitation
    :func:`drain_stream` describes. Each dict carries ``id``, ``event``, ``data``.
    """
    return [{"id": str(e.id), "event": e.type, "data": e.data} for e in hub.events.replay_since(since)]


def pointer_token(pointer: Mapping[str, str]) -> str:
    """A ``{source, ref}`` pointer dict's own ``{source}:{ref}`` ingest token —
    the request-side shape a test builds from the same dict it asserts the response
    (``{source, ref, label, web_url}``) against."""
    return f"{pointer['source']}:{pointer['ref']}"


def ingest(
    hub: HubHarness, pointers: Sequence[Mapping[str, str]], *, promote: bool = True, project: str | None = None
) -> str:
    """Ingest ``pointers`` (as ``{source, ref}`` dicts) into one chunk and, by default,
    promote it to ready — each dict converts to its ``{source}:{ref}`` ingest token.
    ``project`` names the project by id or slug; ``None`` leaves the hub to infer it.

    Pass ``promote=False`` to assert the not-ready resting state a bare ingest leaves."""
    body: dict[str, Any] = {"tokens": [pointer_token(p) for p in pointers]}
    if project is not None:
        body["project"] = project
    resp = hub.client.post("/api/chunks", json=body)
    assert resp.status_code == 201, resp.text
    chunk_id = resp.json()["chunk_id"]
    if promote:
        promoted = hub.client.post(f"/api/chunks/{chunk_id}/promote")
        assert promoted.status_code == 202, promoted.text
    return chunk_id


def chunk_facts_of(hub: HubHarness, chunk_id: str) -> ChunkFacts:
    """A chunk's current facts, or the unminted default — the same fallback every route
    applies, for a test calling a write-verb domain service directly rather than through
    its route (which would otherwise supply this from its own ``ChunkChanged.before``)."""
    return ChunkFacts.or_default(hub.default_adapter(IReadChunkFactsRepository).load_facts(chunk_id))


def write_chunk_pause_facts(tmp_path: Path, chunk_id: str, *facts: tuple[bool, datetime]) -> None:
    """Append ``chunk_pause_facts`` rows for ``chunk_id``, in argument order.

    Not a stand-in for the pause route: this exists for the one thing it cannot express
    — **arbitrary ``set_at`` values**, since the route stamps a single ``clock.now()``.
    Each tuple is ``(paused, set_at)``; write order is the newest-wins order."""
    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'hub.db'}")
    with engine.begin() as conn:
        for paused, set_at in facts:
            conn.execute(
                sa_insert(schema.chunk_pause_facts).values(
                    stamp(schema.chunk_pause_facts, chunk_id=chunk_id, paused=paused, set_at=set_at, set_by="operator")
                )
            )


def seed_user(
    hub: HubHarness, *, username: str, role: Role, email: str | None = None, display_name: str | None = None
) -> User:
    """Insert one ``users`` row directly (a raw-write test helper, mirrors
    ``write_chunk_pause_facts``) with what ``role`` stands for, and return the domain object:
    ``guest``, ``contributor`` or ``admin`` a membership of that role in the default tenant,
    ``superuser`` an ``admin`` membership there and the hub administrator role, ``pending`` neither.

    A test wanting a ``ResolvedIdentity`` seeds the user directly rather than through a
    sign-in."""
    user = User(
        user_id=Id.mint(IdPrefix.USER, hub.clock).value,
        username=username,
        display_name=display_name or username,
        email=email,
        created_at=hub.clock.now(),
    )
    now = hub.clock.now()
    membership = Role.ADMIN if role is Role.SUPERUSER else role
    with hub.engine.begin() as conn:
        conn.execute(
            sa_insert(schema.users).values(
                id=user.user_id,
                username=user.username,
                display_name=user.display_name,
                email=user.email,
                created_at=user.created_at,
            )
        )
        if membership in MEMBERSHIP_ROLES:
            tenant = default_tenant(hub.engine)
            conn.execute(
                sa_insert(schema.membership_facts).values(
                    tenant_id=tenant,
                    user_id=user.user_id,
                    role=membership.value,
                    set_at=now,
                    set_by="migration",
                )
            )
            _seed_tenant_grant(conn, tenant, user.user_id, membership, set_by="migration", at=now)
        if role is Role.SUPERUSER:
            conn.execute(
                sa_insert(schema.hub_admin_facts).values(
                    user_id=user.user_id, granted=True, set_at=now, set_by="migration"
                )
            )
    return user


#: When the seeding helpers below record a fact unless a test names its own time: the harness clock's start.
_SEEDED_AT = datetime(2026, 7, 13, tzinfo=UTC)

#: How long a seeded invitation stays live unless a test names its own lifetime — the hub's default.
_INVITATION_LIFETIME = timedelta(days=7)


def seed_membership(
    engine: Engine, tenant: TenantId, user_id: str, role: Role, *, set_by: str = "test", at: datetime = _SEEDED_AT
) -> None:
    """Record ``user_id`` as a ``role`` member of ``tenant`` — a raw ``membership_facts`` row, as a grant writes."""
    assert role in MEMBERSHIP_ROLES, f"{role} is not a membership role"
    with engine.begin() as conn:
        conn.execute(
            sa_insert(schema.membership_facts).values(
                tenant_id=tenant, user_id=user_id, role=role.value, set_at=at, set_by=set_by
            )
        )
        _seed_tenant_grant(conn, tenant, user_id, role, set_by=set_by, at=at)


def _seed_tenant_grant(
    conn: sa.Connection, tenant: TenantId, user_id: str, role: Role, *, set_by: str, at: datetime
) -> None:
    """The grant of ``tenant``'s built-in ``role`` across it beside a seeded membership, as every membership write
    records one. A tenant seeded without its built-in roles gets none."""
    roles = schema.roles
    role_id = conn.execute(
        hub_scoped(sa.select(roles.c.role_id).where(roles.c.tenant_id == tenant, roles.c.builtin == role.value))
    ).scalar_one_or_none()
    if role_id is None:
        return
    conn.execute(
        hub_scoped(
            sa_insert(schema.grant_facts).values(
                tenant_id=tenant,
                holder_kind="user",
                holder_id=user_id,
                project_id=None,
                role_id=role_id,
                set_at=at,
                set_by=set_by,
            )
        )
    )


def seed_defined_role(engine: Engine, tenant: TenantId, name: str, verbs: Iterable[Permission]) -> str:
    """Define the role ``name`` carrying ``verbs`` in ``tenant``, as a tenant administrator would, and return its id."""
    role_id = Id.mint_at(IdPrefix.ROLE, _SEEDED_AT).value
    with engine.begin() as conn:
        conn.execute(
            hub_scoped(
                sa_insert(schema.roles).values(
                    role_id=role_id, tenant_id=tenant, name=name, builtin=None, revision=1, created_at=_SEEDED_AT
                )
            )
        )
        for verb in verbs:
            conn.execute(
                hub_scoped(sa_insert(schema.role_verbs).values(role_id=role_id, verb=verb.value, tenant_id=tenant))
            )
    return role_id


def seed_grant(
    engine: Engine,
    tenant: TenantId,
    user_id: str,
    project: str | None,
    role_id: str | None,
    *,
    at: datetime = _SEEDED_AT,
) -> None:
    """Grant ``user_id`` the role ``role_id`` in ``project`` of ``tenant`` — across it when ``None`` — or revoke that
    grant when ``role_id`` is ``None``: a raw ``grant_facts`` row, in force from ``at``."""
    with engine.begin() as conn:
        conn.execute(
            hub_scoped(
                sa_insert(schema.grant_facts).values(
                    tenant_id=tenant,
                    holder_kind="user",
                    holder_id=user_id,
                    project_id=project,
                    role_id=role_id,
                    set_at=at,
                    set_by="test",
                )
            )
        )


def seed_hub_admin(engine: Engine, user_id: str, *, set_by: str = "test", at: datetime = _SEEDED_AT) -> None:
    """Grant ``user_id`` the hub administrator role — a raw ``hub_admin_facts`` row, holding no membership."""
    with engine.begin() as conn:
        conn.execute(sa_insert(schema.hub_admin_facts).values(user_id=user_id, granted=True, set_at=at, set_by=set_by))


def seed_invitation(
    engine: Engine,
    tenant: TenantId,
    email: str,
    role: Role,
    *,
    created_by: str = "test",
    at: datetime = _SEEDED_AT,
    lifetime: timedelta = _INVITATION_LIFETIME,
) -> tuple[str, str]:
    """Record a live invitation admitting ``email`` into ``tenant`` as ``role``, issued by ``created_by`` at ``at``
    and expiring ``lifetime`` later, as the hub stores one: the address lowercased, the token only as its hash.
    Returns the invitation's id and the link's plaintext token."""
    assert role in MEMBERSHIP_ROLES, f"{role} is not a membership role"
    invitation_id = Id.mint_at(IdPrefix.INVITATION, at).value
    token = f"test-invitation-{invitation_id}"
    with engine.begin() as conn:
        conn.execute(
            sa_insert(schema.invitations).values(
                invitation_id=invitation_id,
                tenant_id=tenant,
                email=email.lower(),
                role=role.value,
                token_hash=InvitationToken(token).hash,
                created_by=created_by,
                created_at=at,
                expires_at=at + lifetime,
            )
        )
    return invitation_id, token


def graph_yaml() -> str:
    """A scripted ``default-delivery`` graph — build -> review -> deliver — named so the
    hub's lazy ``ensure_default`` reuses it; prompts are inert, the mock runner just
    submits the judgement choice over the wire."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "# build",
                "judgement": {"prompt": "# judge", "choices": {"pass": {"description": "green", "to": "review"}}},
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "review": {
                "executor": "runner",
                "prompt": "# review",
                "session": "fresh",
                "judgement": {"prompt": "# judge", "choices": {"pass": {"description": "clean", "to": "deliver"}}},
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "pass",
                "judgement": {
                    "choices": {
                        "success": {"description": "Delivered.", "to": "done"},
                        "failure": {"description": "Failed to deliver.", "to": "build"},
                    }
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def seed_session(hub: HubHarness, user: User) -> str:
    """Mint a real session for ``user`` via ``AuthService.mint_session`` (#92) and return
    the plaintext session id — a test sets this as the ``bz_session`` cookie or an
    ``Authorization: Bearer`` header."""
    plaintext, _ = hub.resolve_hub(AuthService).mint_session(user)
    return plaintext


def assert_utc_iso(value: object) -> None:
    """Assert ``value`` is a literal ISO-8601 string carrying an explicit UTC offset.

    Pins the wire **bytes**, not a parsed-then-compared value
    (``bzh:utc-instants``): a naive string re-parses fine on the same box that emitted it,
    so only the literal trailing designator (``+00:00`` / ``Z``) catches the bug."""
    assert isinstance(value, str), f"expected an ISO-8601 timestamp string, got {value!r}"
    assert value.endswith("+00:00") or value.endswith("Z"), f"timestamp missing a UTC offset: {value!r}"
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None


def assert_all_timestamps_utc(payload: object) -> None:
    """Recursively walk a response body, applying :func:`assert_utc_iso` to every ``*_at`` key.

    A route test calls this once on its response; a route that later adds a seventh
    timestamp field is covered without the test itself changing.
    """
    if _string_keyed(payload):
        for key, value in payload.items():
            if key.endswith("_at") and value is not None:
                assert_utc_iso(value)
            else:
                assert_all_timestamps_utc(value)
    elif _object_list(payload):
        for item in payload:
            assert_all_timestamps_utc(item)


def seed_chunk_record(stores: ChunkStores, chunk: Chunk) -> None:
    """Insert ``chunk``'s rows the way ingest does — under its pointers' locks — for a fixture
    that needs a chunk without going through an ingest's guard. A chunk built naming no project
    lands in the tenant's only one."""
    connections = cast(Any, stores.record)._store
    with HubTransactions(connections).begin() as begun:
        unit = begun.lock_set(chunks=[], keys=[work_ref_lock(pointer) for pointer in chunk.work_refs])
        if chunk.project_id is None:
            chunk = replace(
                chunk,
                project_id=_only_project_on(connection_for(connections, unit)),
            )
        stores.record.mint(chunk, transaction=unit)


def _only_project_on(conn: sa.Connection) -> ProjectId:
    """The id of the only project of the tenant ``conn`` is scoped to; raises when it holds none or several."""
    projects = schema.projects
    ids = list(conn.execute(statements_of(conn).select(projects, projects.c.project_id)).scalars())
    if len(ids) != 1:
        raise AssertionError(f"a chunk naming no project needs a tenant holding exactly one; it holds {len(ids)}")
    return ProjectId(ids[0])


def make_ready(hub: HubHarness, chunk_id: str) -> None:
    """Promote ``chunk_id`` through the promote service — a replay once promoted — so a claim
    finds it ``ready``. Bypasses the HTTP route: no operator session and no SSE frame."""
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None, f"unknown chunk {chunk_id}"
    hub.default_adapter(PromoteService).promote(chunk)


def claim_route(hub: HubHarness, chunk_id: str, *, runner_id: str = "r1") -> RouteClaimReply:
    """Promote ``chunk_id`` (a replay once promoted) and claim it for ``runner_id`` through POST
    /routes — the route a runner must hold before its first ``lease.minted`` above the claim's
    reservation is admitted. Only a ``ready`` chunk is claimable."""
    make_ready(hub, chunk_id)
    resp = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["env-a"]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def report_lease(
    hub: HubHarness, chunk_id: str, *, epoch: int, seq: int, runner_id: str = "r1", route_token: str | None = None
) -> FactAck:
    """Report a runner-minted ``lease.minted`` fact through POST /events.

    A component test calls this first so the hub knows the chunk's latest epoch.
    ``route_token`` rides the payload; ``None`` omits it, matching a caller
    that never claimed under the plaintext."""
    payload: dict[str, object] = {"chunk_id": chunk_id, "epoch": epoch}
    if route_token is not None:
        payload["route_token"] = route_token
    resp = hub.client.post(
        "/api/fleet/events",
        json={"runner_id": runner_id, "facts": [{"seq": seq, "kind": "lease.minted", "payload": payload}]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def report_escalation(
    hub: HubHarness,
    chunk_id: str,
    *,
    epoch: int,
    seq: int,
    runner_id: str = "r1",
    takeover_command: str = "cd env && claude --resume s",
    **fields: object,
) -> FactAck:
    """Report a runner's ``escalation.recorded`` fact through POST /events — the chunk derives
    ``needs_human`` when the fence admits it. ``fields`` rides the payload verbatim
    (``lease_id``, ``wrapped_takeover_command``, ``cause``, ``detail``, ``route_token``); the
    caller reads ``applied``/``rejected`` off the returned ack."""
    payload: dict[str, object] = {"chunk_id": chunk_id, "epoch": epoch, "takeover_command": takeover_command, **fields}
    resp = hub.client.post(
        "/api/fleet/events",
        json={"runner_id": runner_id, "facts": [{"seq": seq, "kind": "escalation.recorded", "payload": payload}]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def report_question(
    hub: HubHarness, chunk_id: str, *, epoch: int, seq: int, question_id: str = "q_1", runner_id: str = "r1"
) -> FactAck:
    """Report a runner's ``question.asked`` fact through POST /events; the caller reads
    ``applied``/``rejected`` off the returned ack."""
    payload = {"chunk_id": chunk_id, "question_id": question_id, "epoch": epoch, "question": "which?"}
    resp = hub.client.post(
        "/api/fleet/events",
        json={"runner_id": runner_id, "facts": [{"seq": seq, "kind": "question.asked", "payload": payload}]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def chunk_rows(hub: HubHarness, table: sa.Table, chunk_id: str) -> int:
    """How many rows ``table`` holds for ``chunk_id`` — a refusal's proof that nothing was written."""
    with hub.engine.begin() as conn:
        return conn.execute(
            hub_scoped(sa.select(sa.func.count()).select_from(table).where(table.c.chunk_id == chunk_id))
        ).scalar_one()


# Migration-test scaffolding: `graphs`/`chunks` carry no revision-pinned shape, so these
# seeds are shared. A revision's own frozen table-under-test must NOT move here. `tenant_id`
# and `project_id` are written only when the store the seed runs against has the column.

_GRAPHS = sa.Table(
    "graphs",
    sa.MetaData(),
    sa.Column("graph_id", sa.String, primary_key=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("entry_node_id", sa.String, nullable=False),
    sa.Column("definition_yaml", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime, nullable=False),
    sa.Column("tenant_id", sa.String),
)

_CHUNKS = sa.Table(
    "chunks",
    sa.MetaData(),
    sa.Column("chunk_id", sa.String, primary_key=True),
    sa.Column("graph_id", sa.String, nullable=False),
    sa.Column("minted_at", sa.DateTime, nullable=False),
    sa.Column("tenant_id", sa.String),
    sa.Column("project_id", sa.String),
)


def _stamp_as_stored(conn: sa.Connection, table: sa.Table, values: dict[str, Any]) -> dict[str, Any]:
    """``values`` carrying the store's only tenant when the store's own ``table`` has a ``tenant_id``
    column, and that tenant's only project when it has a ``project_id`` column — decided by the
    store's revision, not today's schema, so the seed fits any revision."""
    stored = {column["name"] for column in sa.inspect(conn).get_columns(table.name)}
    if "tenant_id" in stored:
        values["tenant_id"] = only_tenant_subquery()
    if "project_id" in stored:
        values["project_id"] = only_project_subquery()
    return values


def migrate_to(tmp_path: Path, revision: str) -> tuple[MigrationRunner, Engine]:
    """A hub store migrated to ``revision``, ready for a test's own revision-pinned seed
    rows. The returned runner is the same handle a test upgrades onward from (e.g. to
    ``"head"``) once its seed is in place. The engine is plain, so the tenant statement guard
    watches every adapter a test wires over it; a seed written at a pinned revision through
    today's ``schema`` tables, outside any tenant scope, goes through ``hub_scoped_engine``."""
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    runner = Migrations(HubConfig(root=tmp_path, db_url=db_url), MIGRATION_CLOCK).runner
    if revision == "head" and not (tmp_path / "hub.db").exists():
        migrated_hub_at(db_url)
    else:
        runner.upgrade(revision)
    return runner, create_engine_from_url(db_url)


def seed_graph(conn: sa.Connection, graph_id: str, *, at: datetime) -> None:
    """Seed one ``graphs`` parent row — the FK a seeded chunk needs, at any revision."""
    values = {"graph_id": graph_id, "name": "g", "entry_node_id": "nd_1", "definition_yaml": "", "created_at": at}
    conn.execute(sa.insert(_GRAPHS).values(_stamp_as_stored(conn, _GRAPHS, values)))


def mint_graph(
    engine: Engine, graph_id: str, *, name: str, nodes: dict[str, str], at: datetime, tenant: TenantId | None = None
) -> None:
    """Mint one graph with real, named nodes through the graph store's own write path —
    ``nodes`` maps node id to node name, the first being the entry — in ``tenant``, the store's
    only one when ``None``. ``seed_graph`` writes no ``graph_nodes``, so a test that needs names
    to resolve mints through here."""
    node_rows = [
        Node(
            node_id=node_id,
            graph_id=graph_id,
            name=node_name,
            executor=Executor.RUNNER,
            prompt="p",
            checks=[],
            produces=[],
            session=SessionMode.FRESH,
            judged_by=JudgedBy.WORKER,
            retries_max=None,
            retries_exhausted=None,
        )
        for node_id, node_name in nodes.items()
    ]
    graph = Graph(
        graph_id=graph_id, name=name, entry_node_id=node_rows[0].node_id, nodes=node_rows, edges=[], created_at=at
    )
    connections = hub_store_connections(engine) if tenant is None else scoped_connections(engine, tenant)
    GraphStore(connections).mint(graph, definition_yaml="", at=at)


def seed_chunk(
    conn: sa.Connection, chunk_id: str, *, graph_id: str, at: datetime, project_id: str | None = None
) -> None:
    """Seed one ``chunks`` parent row — the FK a seeded route/pointer/etc. needs — in ``project_id``, the
    tenant's only project when ``None``."""
    values: dict[str, Any] = {"chunk_id": chunk_id, "graph_id": graph_id, "minted_at": at}
    if project_id is not None:
        values["project_id"] = project_id
    conn.execute(sa.insert(_CHUNKS).values(_stamp_as_stored(conn, _CHUNKS, values)))


def seed_lease(engine: Engine, chunk_id: str, *, epoch: int, runner_id: str, at: datetime) -> None:
    """Seed one hub ``lease_facts`` row with its epoch's owner — a runner's, or the hub's for
    ``runner_id`` ``hub`` — the shape an admitted mint leaves, for a test that only needs the
    chunk's fence at ``epoch``. Head-schema only."""
    with engine.begin() as conn:
        conn.execute(
            sa.insert(schema.lease_facts).values(
                stamp(schema.lease_facts, chunk_id=chunk_id, epoch=epoch, runner_id=runner_id, minted_at=at)
            )
        )
        conn.execute(
            sa.insert(schema.epoch_owners).values(
                stamp(
                    schema.epoch_owners,
                    chunk_id=chunk_id,
                    epoch=epoch,
                    runner_id=None if runner_id == "hub" else runner_id,
                    recorded_at=at,
                )
            )
        )


def seed_work_item(
    connections: ScopedConnections,
    *,
    source: str = "hub",
    graph_id: str,
    title: str = "t",
    body: str = "b",
    author: WorkItemAuthor,
    stated_priority: str | None = None,
    at: datetime,
    project_id: ProjectId | None = None,
) -> HubWorkItem:
    """Seed one hub-owned work item plus its resting chunk, through a :class:`WorkItemStore` and a
    :class:`ChunkRecordStore` over ``connections``, in ``project_id`` — the tenant's only project when ``None`` —
    mirroring production's own mint (``WorkItemEditService.create``): the ref allocated first, then the mint pair in
    one unit locking the pointer. There is no chunkless filing path to seed around. Callers still seed
    ``graph_id``'s own row first (``seed_graph``); this only seeds the item and its chunk."""
    store = WorkItemStore(connections)
    ref = store.allocate_ref(source)
    pointer = WorkRef(source=source, ref=ref)
    project = project_id if project_id is not None else ProjectId(_only_project_of(connections))
    chunk = Chunk(chunk_id=f"ch_{ref}", graph_id=graph_id, work_refs=[pointer], minted_at=at, project_id=project)
    with tenant_transactions(connections).begin() as transaction:
        return mint_item(
            store,
            ChunkRecordStore(connections, FixedClock(at)),
            pointer=pointer,
            title=title,
            body=body,
            author=author,
            stated_priority=stated_priority,
            at=at,
            chunk=chunk,
            transaction=transaction.lock_set(keys=[work_ref_lock(pointer)]),
        )


@contextmanager
def capture_statements(engine: Engine) -> Generator[list[tuple[str, Any]]]:
    """Every statement ``engine`` issues while the context is open, in issue order —
    statement text plus its bound parameters, ready to re-run later (e.g. under
    ``EXPLAIN QUERY PLAN``) with no drift from what was actually sent."""
    statements: list[tuple[str, Any]] = []

    def _listener(
        conn: sa.Connection, cursor: object, statement: str, parameters: Any, context: object, executemany: bool
    ) -> None:
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def count_queries(engine: Engine, fn: Callable[[], object]) -> int:
    """How many statements ``fn`` issues on ``engine`` — what a bulk-read test asserts is
    flat as the fleet grows, rather than growing per chunk."""
    with capture_statements(engine) as statements:
        fn()
    return len(statements)


@contextmanager
def connection_checkouts(engine: Engine) -> Generator[list[object]]:
    """Every connection ``engine``'s pool hands out while the context is open, in checkout order — what a test asserts
    a read stays on one connection by, beside :func:`count_queries`."""
    checkouts: list[object] = []

    def _listener(dbapi_connection: object, record: object, proxy: object) -> None:
        checkouts.append(dbapi_connection)

    event.listen(engine, "checkout", _listener)
    try:
        yield checkouts
    finally:
        event.remove(engine, "checkout", _listener)


def most_bound_per_statement(engine: Engine, fn: Callable[[], object], ids: Collection[str]) -> int:
    """The most of ``ids`` any one statement ``fn`` issues on ``engine`` binds — what a batching test holds at or
    under a lowered ``BATCH_SIZE``."""
    with capture_statements(engine) as statements:
        fn()
    return max((sum(p in ids for p in parameters) for _, parameters in statements), default=0)


def count_rows_read(engine: Engine, fn: Callable[[], object]) -> int:
    """How many rows ``fn``'s ``SELECT`` statements return on ``engine`` — the row-volume
    counterpart of :func:`count_queries`. A statement count stays flat while a read still
    fetches (and derives) a row per chunk ever minted; this is what a live-set read asserts
    is flat as only the terminal-chunk count grows (``bzh:live-set-read``). Each captured
    ``SELECT`` is re-counted on a separate connection with its exact parameters."""
    with capture_statements(engine) as statements:
        fn()
    total = 0
    with engine.connect() as conn:
        for statement, parameters in statements:
            if statement.lstrip().upper().startswith("SELECT"):
                total += conn.exec_driver_sql(f"SELECT count(*) FROM ({statement})", parameters).scalar_one()
    return total


def explain_query_plan(engine: Engine, statement: str, parameters: Any) -> Sequence[sa.Row[Any]]:
    """Runs ``EXPLAIN QUERY PLAN`` for one captured statement, re-executed with its exact
    captured parameters."""
    with engine.connect() as conn:
        return conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters).all()


_SCAN_OR_SEARCH = re.compile(r"^(SCAN|SEARCH) (\S+)(.*)$")
_TENANT_PREFIX_ONLY = re.compile(r"INDEX \S+ \(tenant_id=\?\)$")
_ALIASED_FROM_ITEM = re.compile(r"\b(?:FROM|JOIN)\s+(\w+)\s+AS\s+(\w+)", re.IGNORECASE)


def _statement_aliases(statement: str) -> dict[str, str]:
    """Maps every ``<table> AS <alias>`` from item in ``statement`` back to its real table —
    a plan row names the alias sqlite was given, not the table it reads (e.g. ``leases``
    joined to itself as ``later_escalation_leases`` for a self-correlated NOT EXISTS)."""
    return {alias: table for table, alias in _ALIASED_FROM_ITEM.findall(statement)}


def _offending_table(detail: str, tables: set[str], aliases: dict[str, str]) -> str | None:
    """``detail`` is a plan row's last column, e.g. ``SCAN t``, ``SEARCH t USING INDEX ix (...)``, or ``SEARCH t USING
    AUTOMATIC COVERING INDEX (...)``; ``t`` may itself be an alias, resolved back to its real table via ``aliases``.
    Offends when the resolved table names one of ``tables`` and the plan reads it whole: a bare scan, any search or scan
    through sqlite's own automatic index, a full walk of a named index (``SCAN t USING [COVERING] INDEX ix``), or a
    search that seeks only the tenant (``SEARCH t USING INDEX ix (tenant_id=?)``) — a scoped read always carries
    ``tenant_id = ?``, so a tenant-led index searched by that alone walks every row the tenant holds."""
    match = _SCAN_OR_SEARCH.match(detail)
    if match is None:
        return None
    verb, name, rest = match.groups()
    table = aliases.get(name, name)
    if table not in tables:
        return None
    if "AUTOMATIC" in rest or verb == "SCAN":
        return table
    if _TENANT_PREFIX_ONLY.search(rest):
        return table
    return None


def offending_index_scans(
    engine: Engine, statements: Iterable[tuple[str, Any]], tables: Iterable[str]
) -> list[tuple[str, sa.Row[Any]]]:
    """Re-runs every distinct captured ``SELECT`` in ``statements`` under ``EXPLAIN QUERY
    PLAN`` and returns ``(table, plan row)`` for each row that reads one of ``tables`` whole
    (:func:`_offending_table` names the plans) — the shared classifier a component-tier gate
    drives per store against its own table vocabulary."""
    vocabulary = set(tables)
    offenders: list[tuple[str, sa.Row[Any]]] = []
    seen: set[str] = set()
    for statement, parameters in statements:
        if not statement.lstrip().upper().startswith("SELECT"):
            continue
        if statement in seen:
            continue
        seen.add(statement)
        aliases = _statement_aliases(statement)
        for row in explain_query_plan(engine, statement, parameters):
            table = _offending_table(row.detail, vocabulary, aliases)
            if table is not None:
                offenders.append((table, row))
    return offenders


class InMemoryEgressWriter:
    """An in-process :class:`IEgressWriter` — holds placed batches and manifests, runs the shared row validation.

    ``fail`` set makes every write and commit return that failure."""

    def __init__(self) -> None:
        self.batches: list[EgressBatch] = []
        self.manifests: list[tuple[EgressPass, tuple[PlacedFile, ...]]] = []
        self.fail: EgressFailure | None = None

    def write(self, batch: EgressBatch) -> FilesWritten | EgressFailure:
        if self.fail is not None:
            return self.fail
        if (invalid := validate_batch(batch)) is not None:
            return invalid
        self.batches.append(batch)
        if not batch.rows:
            return FilesWritten(())
        schema = batch.schema
        return FilesWritten(
            (
                PlacedFile(
                    path=f"{schema.name}/v{schema.major_version}/date={batch.partition}/{len(self.batches)}",
                    dataset=schema.name,
                    version=schema.major_version,
                    partition=batch.partition,
                    rows=len(batch.rows),
                    first_position=batch.rows[0].position,
                    last_position=batch.rows[-1].position,
                    sha256="0" * 64,
                ),
            )
        )

    def commit_pass(self, egress_pass: EgressPass, placed: Sequence[PlacedFile]) -> ManifestCommitted | EgressFailure:
        if self.fail is not None:
            return self.fail
        self.manifests.append((egress_pass, tuple(placed)))
        return ManifestCommitted(f"_manifests/{len(self.manifests)}.json")


_in_memory_egress_writer_conforms: type[IEgressWriter] = InMemoryEgressWriter


_DRAINABLE_SOURCE = "wsrc_github"
_DRAINABLE_FORGE = "frg_drainable_github"
_DRAINABLE_CREDENTIAL = "cred_drainable_github"
#: The secret the credential reads; the history stores no value for it, so no hub key need open one.
_DRAINABLE_SECRET = "drainable-token"


def seed_drainable_history(
    conn: sa.Connection, tenant: TenantId, *, graph_id: str, node_id: str, at: datetime, open_refs: int = 1
) -> None:
    """Give ``tenant`` a whole chunk history whose tables a deletion drains apart, every hub invariant holding over it
    while it is whole. Chunk ``ch_ran`` was claimed by runner ``r1`` (its route, token and lease at an epoch the runner
    owns), migrated by that runner's landing — which released the route — restarted at a hub-owned epoch, and completed
    with one work ref whose close was enqueued and retired; chunk ``ch_open`` holds ``open_refs`` work refs and nothing
    else. Both chunks pin ``graph_id``, the tenant's own, whose ``node_id`` a runner executes, and name the source
    the work source ``github`` (id ``wsrc_github``) on the forge ``github``, acting with the credential ``github``, which the
    tenant's only project linked at ``at``.
    Partway through a drain the epoch owners, route facts and close intents are gone while the restart, the migration,
    the completion and some work refs are not. Chunk ids are global: one store holds one such history."""
    later = at + timedelta(seconds=1)
    rows: list[tuple[sa.Table, dict[str, Any]]] = [
        (
            schema.forges,
            {
                "forge_id": _DRAINABLE_FORGE,
                "slug": "github",
                "name": "GitHub",
                "kind": "github",
                "api_base": GITHUB_API_BASE,
                "revision": 1,
                "created_at": at,
                "created_by": "seed",
            },
        ),
        (
            schema.credentials,
            {
                "credential_id": _DRAINABLE_CREDENTIAL,
                "slug": "github",
                "name": "github",
                "forge_id": _DRAINABLE_FORGE,
                "binding": "github.token",
                "secret_name": _DRAINABLE_SECRET,
                "settings": "{}",
                "authority": f"secret/{_DRAINABLE_SECRET}",
                "revision": 1,
                "created_at": at,
                "created_by": "seed",
            },
        ),
        (
            schema.work_sources,
            {
                "work_source_id": _DRAINABLE_SOURCE,
                "forge_id": _DRAINABLE_FORGE,
                "credential_id": _DRAINABLE_CREDENTIAL,
                "slug": "github",
                "name": "github",
                "provider": "github",
                "locator": "acme/app",
                "annotate": False,
                "revision": 1,
                "created_at": at,
                "created_by": "seed",
            },
        ),
        (schema.chunks, {"chunk_id": "ch_ran", "graph_id": graph_id, "minted_at": at, "model": "m"}),
        (schema.chunks, {"chunk_id": "ch_open", "graph_id": graph_id, "minted_at": at, "model": "m"}),
        (schema.epoch_owners, {"chunk_id": "ch_ran", "epoch": 1, "runner_id": "r1", "recorded_at": at}),
        (
            schema.route_created,
            {
                "route_id": "rt_ran",
                "chunk_id": "ch_ran",
                "runner_id": "r1",
                "workspace_id": "w",
                "created_at": at,
                "seq": 1,
            },
        ),
        (schema.route_token_minted, {"chunk_id": "ch_ran", "token_hash": "h", "seq": 2, "minted_at": at}),
        (schema.lease_facts, {"chunk_id": "ch_ran", "epoch": 1, "runner_id": "r1", "minted_at": at}),
        (
            schema.chunk_migrations,
            {
                "migration_id": "mg_ran",
                "chunk_id": "ch_ran",
                "from_node_id": node_id,
                "from_graph_id": graph_id,
                "to_graph_id": graph_id,
                "landed_node_id": node_id,
                "epoch": 1,
                "recorded_at": at,
            },
        ),
        (schema.route_released, {"chunk_id": "ch_ran", "released_at": later, "seq": 3}),
        (schema.epoch_owners, {"chunk_id": "ch_ran", "epoch": 2, "runner_id": None, "recorded_at": later}),
        (
            schema.chunk_restarts,
            {
                "chunk_id": "ch_ran",
                "graph_id": graph_id,
                "to_node_id": node_id,
                "epoch": 2,
                "restarted_by": "op",
                "recorded_at": later,
            },
        ),
        (schema.chunk_completed, {"chunk_id": "ch_ran", "completed_at": later, "completed_by": "op"}),
        (schema.chunk_work_refs, {"chunk_id": "ch_ran", "source": _DRAINABLE_SOURCE, "ref": "1"}),
        (
            schema.close_intents,
            {"chunk_id": "ch_ran", "source": _DRAINABLE_SOURCE, "ref": "1", "enqueued_at": later, "retired_at": later},
        ),
    ]
    for table, values in rows:
        conn.execute(hub_scoped(sa.insert(table)).values(stamp(table, tenant_id=tenant, **values)))
    projects = schema.projects.c
    project_id = conn.execute(
        hub_scoped(sa.select(projects.project_id).where(projects.tenant_id == tenant))
    ).scalar_one()
    link = {"tenant_id": tenant, "project_id": project_id, "work_source_id": _DRAINABLE_SOURCE}
    conn.execute(hub_scoped(sa.insert(schema.project_source_links)).values(**link, revision=1))
    conn.execute(
        hub_scoped(sa.insert(schema.project_source_link_facts)).values(**link, linked=True, set_at=at, set_by="seed")
    )
    if open_refs:
        conn.execute(
            hub_scoped(sa.insert(schema.chunk_work_refs)),
            [
                {"tenant_id": tenant, "chunk_id": "ch_open", "source": _DRAINABLE_SOURCE, "ref": f"o{n}"}
                for n in range(open_refs)
            ],
        )


def trace_sweep_of(hub: HubHarness) -> TraceExportSweep | None:
    """The process container's fleet-trace export sweep, ``None`` while the trace export is off."""
    return hub.process.resolver.get(TraceExportSweep | None)


def egress_sweep_of(hub: HubHarness) -> EgressSweep | None:
    """The process container's fact-egress export sweep, ``None`` while the export is off."""
    return hub.process.resolver.get(EgressSweep | None)
