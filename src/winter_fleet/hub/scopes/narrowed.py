"""The narrowed reads: a second family of read ports, opened for one request beneath its tenant's scope over a store
scope that covers the projects the request may read — a set of them, or every one for a tenant-wide caller.

Every adapter of a tenant scope is one instance shared by every caller, so a narrowed scope is never given to one
(``src/winter_fleet/hub/scopes/tenants.py`` refuses it). :class:`NarrowedReads` holds adapters of its own instead, each
over the tenant's connections confined to the request's projects, which
``src/winter_fleet/hub/store/narrowed_wiring.py`` opens. It hands each out as a port type of its own — not the
tenant's port — so a route cannot be handed the shared one in its place. Every read through it returns only the named
projects' rows, and a write beneath it raises ``NarrowedWrite``."""

from __future__ import annotations

import builtins
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from typing import Final, Protocol

from winter_fleet.foundation.marks import Icon
from winter_fleet.hub.domain.chunk.close_read import CloseAttempt, CloseClosure, CloseIntent
from winter_fleet.hub.domain.chunk.delivery_read import LandingFact
from winter_fleet.hub.domain.chunk.dependencies import HiddenDependencies
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, HubWorkItem, WorkRef
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.route import IReadChunkRouteRepository
from winter_fleet.hub.domain.chunk.ports.runner_requeues import IReadChunkRunnerRequeuesRepository
from winter_fleet.hub.domain.config.check_definitions import (
    CheckOwner,
    Collection,
    IReadCheckRepository,
    ProjectChecks,
)
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential, IReadCredentialRepository
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeId, IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryId,
    RepositorySlug,
)
from winter_fleet.hub.domain.config.work_sources import (
    ConfiguredWorkSource,
    IReadWorkSourceRepository,
    WorkSourceId,
    WorkSourceSlug,
)
from winter_fleet.hub.domain.delivery.lines import FlowLineFactory
from winter_fleet.hub.domain.delivery.node_defaults import LiveNodeDefaults
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows, IReadFlowViews
from winter_fleet.hub.domain.graph.model import (
    Graph,
    GraphSummary,
    IReadGraphBodies,
    IReadGraphMarks,
    IReadGraphRepository,
    MarkedGraphs,
)
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.mark_icons import IReadMarkIcons
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, ReadTransaction
from winter_fleet.hub.domain.operations.queue import QueueOrder
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, RepositoryLink, SourceLink
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectId, ProjectSlug
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfigs
from winter_fleet.hub.domain.projects.targets import ChunkTargets
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading, UrgencyView
from winter_fleet.hub.domain.work_items.ports import IReadWorkItemRepository
from winter_fleet.hub.scopes.narrowed_garden import (
    NarrowedCadenceReads,
    NarrowedFindingReads,
    NarrowedProposalReads,
    NarrowedRoutineReads,
    NarrowedRunReads,
    NarrowedScopeReads,
)
from winter_fleet.hub.tenancy import AllProjects, StoreScope
from winter_fleet.hub.work_sources.hub_items import HubItemSource
from winter_fleet.hub.work_sources.registry import label_from_binding
from winter_fleet.hub.work_sources.source import (
    IWorkSource,
    IWorkSourceBatchReader,
    IWorkSourceRegistry,
    WorkItem,
    WorkSourceError,
)


class NarrowedReadUnits:
    """Opens one read transaction the request's narrowed reads share, so what they read is of one moment."""

    def __init__(self, units: IHubReadUnits) -> None:
        self._units = units

    def read(self) -> AbstractContextManager[ReadTransaction]:
        return self._units.read()


class NarrowedChunkReads:
    """The chunk records a narrowed request may read."""

    def __init__(self, records: IReadChunkRecordRepository) -> None:
        self._records = records

    def exists(self, chunk_id: str) -> bool:
        return self._records.exists(chunk_id)

    def get(self, chunk_id: str, *, transaction: ReadTransaction | None = None) -> Chunk | None:
        return self._records.get(chunk_id, transaction=transaction)

    def get_many(self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Chunk]:
        return self._records.get_many(chunk_ids, transaction=transaction)

    def list_all(self) -> list[Chunk]:
        return self._records.list_all()


class NarrowedProjectReads:
    """The projects a narrowed request may read. ``tenants`` reads every one of the tenant's, ``None`` when the request
    itself does."""

    def __init__(self, projects: IReadProjectRepository, tenants: IReadProjectRepository | None) -> None:
        self._projects = projects
        self._tenants = tenants

    def get(self, project_id: ProjectId, *, transaction: ReadTransaction | None = None) -> Project | None:
        return self._projects.get(project_id, transaction=transaction)

    def get_many(
        self, project_ids: list[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, Project]:
        return self._projects.get_many(project_ids, transaction=transaction)

    def list_all(self) -> list[Project]:
        return self._projects.list_all()

    def get_by_slug(self, slug: ProjectSlug) -> Project | None:
        return self._projects.get_by_slug(slug)

    def get_by_former_slug(self, slug: ProjectSlug) -> Project | None:
        return self._projects.get_by_former_slug(slug)

    def resolve(self, value: str) -> Project | None:
        return self._projects.resolve(value)

    def hidden(self, value: str) -> ProjectId | None:
        """The id of the project ``value``, which :meth:`resolve` did not find, names beyond the request's own. It is
        for refusing the request alone: a caller who does not reach that project is answered as for a missing one."""
        found = None if self._tenants is None else self._tenants.resolve(value)
        return None if found is None else found.project_id


class NarrowedLinkReads:
    """The standing links of the projects a narrowed request may read."""

    def __init__(self, links: IReadProjectLinks) -> None:
        self._links = links

    def sources_of(self, project_id: ProjectId) -> list[SourceLink]:
        return self._links.sources_of(project_id)

    def repositories_of(
        self, project_id: ProjectId, *, transaction: ReadTransaction | None = None
    ) -> list[RepositoryLink]:
        return self._links.repositories_of(project_id, transaction=transaction)


class NarrowedCheckReads:
    """The setup checks of the projects a narrowed request may read, and of the repositories they link."""

    def __init__(self, checks: IReadCheckRepository) -> None:
        self._checks = checks

    def for_project(self, project_id: str, transaction: ReadTransaction | None = None) -> ProjectChecks:
        return self._checks.for_project(project_id, transaction)

    def get(self, owner: CheckOwner) -> Collection:
        return self._checks.get(owner)


class NarrowedRepositoryReads:
    """The repositories linked by a project a narrowed request may read. ``tenants`` reads every one of the tenant's,
    ``None`` when the request itself does."""

    def __init__(
        self, repositories: IReadRepositoryRecordRepository, tenants: IReadRepositoryRecordRepository | None
    ) -> None:
        self._repositories = repositories
        self._tenants = tenants

    def get_many(
        self, repository_ids: list[RepositoryId], *, transaction: ReadTransaction | None = None
    ) -> dict[RepositoryId, ConfiguredRepository]:
        return self._repositories.get_many(repository_ids, transaction=transaction)

    def list_all(self, *, include_retired: bool) -> list[ConfiguredRepository]:
        return self._repositories.list_all(include_retired=include_retired)

    def get_by_former_slug(self, slug: RepositorySlug) -> ConfiguredRepository | None:
        return self._repositories.get_by_former_slug(slug)

    def resolve(self, value: str) -> ConfiguredRepository | None:
        return self._repositories.resolve(value)

    def hides(self, value: str) -> bool:
        """Whether ``value``, which :meth:`resolve` did not find, names a repository hidden from the request. It says
        only that, for the request's span to record a refusal; the caller is answered as for a missing one."""
        return self._tenants is not None and self._tenants.resolve(value) is not None


class NarrowedWorkSourceReads:
    """The configured work sources linked by a project a narrowed request may read. ``tenants`` reads every one of the
    tenant's, ``None`` when the request itself does."""

    def __init__(self, work_sources: IReadWorkSourceRepository, tenants: IReadWorkSourceRepository | None) -> None:
        self._work_sources = work_sources
        self._tenants = tenants

    def get_many(self, work_source_ids: list[WorkSourceId]) -> dict[WorkSourceId, ConfiguredWorkSource]:
        return self._work_sources.get_many(work_source_ids)

    def list_all(self, *, include_retired: bool) -> list[ConfiguredWorkSource]:
        return self._work_sources.list_all(include_retired=include_retired)

    def get_by_former_slug(self, slug: WorkSourceSlug) -> ConfiguredWorkSource | None:
        return self._work_sources.get_by_former_slug(slug)

    def resolve(self, value: str) -> ConfiguredWorkSource | None:
        return self._work_sources.resolve(value)

    def hides(self, value: str) -> bool:
        """Whether ``value``, which :meth:`resolve` did not find, names a source hidden from the request. It says only
        that, for the request's span to record a refusal; the caller is answered as for a missing one."""
        return self._tenants is not None and self._tenants.resolve(value) is not None


class NarrowedForgeReads:
    """The forges a listed record names: the tenant's own, so a read narrowed to a set of projects finds none."""

    def __init__(self, forges: IReadForgeRepository) -> None:
        self._forges = forges

    def get_many(self, forge_ids: list[ForgeId]) -> dict[ForgeId, ConfiguredForge]:
        return self._forges.get_many(forge_ids)


class NarrowedCredentialReads:
    """The credentials a listed record names: the tenant's own, so a read narrowed to a set of projects finds none."""

    def __init__(self, credentials: IReadCredentialRepository) -> None:
        self._credentials = credentials

    def get_many(self, credential_ids: list[CredentialId]) -> dict[CredentialId, ConfiguredCredential]:
        return self._credentials.get_many(credential_ids)


class NarrowedRunnerNames:
    """The names of the runners a view names: the tenant's own, so a read narrowed to a set of projects finds none."""

    def __init__(self, runners: IReadRunnerRegistry) -> None:
        self._runners = runners

    def names_for(self, runner_ids: Iterable[str]) -> Mapping[str, str]:
        return self._runners.names_for(runner_ids)


class NarrowedUrgencyReads:
    """Every urgency of the tenant, each counting the open chunks of the projects a narrowed request may read."""

    def __init__(self, reading: UrgencyReading) -> None:
        self._reading = reading

    def resolve(self, key: str) -> Urgency | None:
        return self._reading.resolve(key)

    def list(self, *, include_retired: bool = False) -> list[UrgencyView]:
        return self._reading.list(include_retired=include_retired)

    def view(self, urgency: Urgency) -> UrgencyView:
        return self._reading.view(urgency)

    def by_id(self) -> dict[UrgencyId, Urgency]:
        return self._reading.by_id()

    def default_id(self) -> UrgencyId:
        return self._reading.default_id()

    def icon(self, urgency: Urgency) -> Icon | None:
        return self._reading.icon(urgency)


class NarrowedGraphReads:
    """Every graph of the tenant: a graph is every project's alike."""

    def __init__(self, graphs: IReadGraphRepository, bodies: IReadGraphBodies, marks: IReadGraphMarks) -> None:
        self._graphs = graphs
        self._bodies = bodies
        self._marks = marks

    def get(self, graph_id: str) -> Graph | None:
        return self._graphs.get(graph_id)

    def list_summaries(self) -> list[GraphSummary]:
        return self._graphs.list_summaries()

    def retired_graph_ids(self) -> set[str]:
        return self._graphs.retired_graph_ids()

    def is_retired(self, graph_id: str) -> bool:
        return self._graphs.is_retired(graph_id)

    def follow_latest(self, graph_id: str) -> bool | None:
        return self._graphs.follow_latest(graph_id)

    def load_node_names(self, graph_ids: Sequence[str]) -> dict[str, dict[str, str]]:
        return self._graphs.load_node_names(graph_ids)

    def definition_yaml(self, graph_id: str) -> str | None:
        return self._bodies.definition_yaml(graph_id)

    def marked(self) -> MarkedGraphs:
        return self._marks.marked()


class NarrowedMarkIcons:
    """The icons marks name: every project's alike."""

    def __init__(self, icons: IReadMarkIcons) -> None:
        self._icons = icons

    def holds(self, digest: str) -> bool:
        return self._icons.holds(digest)

    def get(self, digest: str) -> Icon | None:
        return self._icons.get(digest)


class NarrowedWorkItemReads:
    """The hub-owned work items of the projects a narrowed request may read."""

    def __init__(self, items: IReadWorkItemRepository) -> None:
        self._items = items

    def get(self, pointer: WorkRef) -> HubWorkItem | None:
        return self._items.get(pointer.source, pointer.ref)

    # `list` names this method within the class body, so the return type spells the builtin.
    def list(self, source: str, *, limit: int) -> builtins.list[HubWorkItem]:
        return self._items.list(source, limit=limit)


class NarrowedHolderReads:
    """Which live chunk of the projects a narrowed request may read holds each work ref."""

    def __init__(self, holders: LiveHolderReads) -> None:
        self._holders = holders

    def live_holders(self, pointers: Iterable[WorkRef]) -> dict[WorkRef, str]:
        return self._holders.live_holders(pointers)

    def find_live_holder(self, pointer: WorkRef) -> str | None:
        return self._holders.find_live_holder(pointer)


class _WithheldSource:
    """A configured source whose failures say only that an item could not be read, never why."""

    def __init__(self, source: IWorkSource, name: str) -> None:
        self._source = source
        self._name = name

    def parse(self, token: str) -> WorkRef | None:
        return self._source.parse(token)

    def fetch(self, pointer: WorkRef) -> WorkItem:
        try:
            return self._source.fetch(pointer)
        except (WorkSourceError, ValueError) as exc:
            raise self._unread(pointer) from exc

    def label(self, pointer: WorkRef) -> str | None:
        return self._source.label(pointer)

    def web_url(self, pointer: WorkRef, *, live_holder: str | None) -> str | None:
        return self._source.web_url(pointer, live_holder=live_holder)

    def forge_reference(self, pointer: WorkRef) -> str | None:
        return self._source.forge_reference(pointer)

    def _unread(self, pointer: WorkRef) -> WorkSourceError:
        return WorkSourceError(f"{self._name}#{pointer.ref} could not be read")


class _WithheldBatchSource(_WithheldSource):
    """A :class:`_WithheldSource` over a source that also reads in batches."""

    def __init__(self, source: IWorkSource, batch: IWorkSourceBatchReader, name: str) -> None:
        super().__init__(source, name)
        self._batch = batch

    def fetch_many(
        self, pointers: Sequence[WorkRef], *, include_comments: bool
    ) -> Mapping[WorkRef, WorkItem | WorkSourceError]:
        outcomes = self._batch.fetch_many(pointers, include_comments=include_comments)
        return {
            pointer: outcome if isinstance(outcome, WorkItem) else self._unread(pointer)
            for pointer, outcome in outcomes.items()
        }


class NarrowedWorkContents:
    """What a narrowed request may ask its work sources for: how a ref it reads displays, and the item behind it.

    The hub's own items are read through the narrowed store. A configured source is asked through the tenant's registry,
    which acts with the tenant's credential; a caller without the tenant-wide view learns that the source or an item of
    it could not be read, never of the forge, credential, or secret at fault."""

    def __init__(self, hub_items: HubItemSource, configured: IWorkSourceRegistry, *, tenant_view: bool) -> None:
        self._hub_items = hub_items
        self._configured = configured
        self._tenant_view = tenant_view

    def get(self, source: str) -> IWorkSource | None:
        if source == RESERVED_HUB_SOURCE_NAME:
            return self._hub_items
        if self._tenant_view:
            return self._configured.get(source)
        name = self.source_label(source)
        try:
            bound = self._configured.get(source)
        except WorkSourceError as exc:
            raise WorkSourceError(f"work source {name} could not be read") from exc
        if bound is None:
            return None
        if isinstance(bound, IWorkSourceBatchReader):
            return _WithheldBatchSource(bound, bound, name)
        return _WithheldSource(bound, name)

    def batch_reader(self, source: str) -> IWorkSourceBatchReader | None:
        bound = self.get(source)
        return bound if isinstance(bound, IWorkSourceBatchReader) else None

    def source_label(self, source: str) -> str:
        return source if source == RESERVED_HUB_SOURCE_NAME else self._configured.source_label(source)

    def label(self, pointer: WorkRef) -> str:
        return label_from_binding(pointer, self.get(pointer.source), lambda: self.source_label(pointer.source))

    def annotates(self, source: str) -> bool:
        """Whether ``source`` has an annotator."""
        return self._configured.annotator(source) is not None

    def browsable(self, source: str) -> bool:
        """Whether ``source`` has browsable items."""
        return self._configured.editor(source) is not None


#: More rows than one chunk ever has of a kind.
_EVERY_ROW: Final = 2**31 - 1


class NarrowedDeliveryReads:
    """What a chunk landed and what closing its work refs met. ``numbered`` gives each row its place among its chunk's
    rows of its kind, from one, in place of a sequence that counts every project's."""

    def __init__(self, delivery: IReadChunkDeliveryRepository, *, numbered: bool) -> None:
        self._delivery = delivery
        self._numbered = numbered

    def close_intents(self, chunk_id: str, *, after: int, limit: int) -> list[CloseIntent]:
        if not self._numbered:
            return self._delivery.close_intents(chunk_id, after=after, limit=limit)
        rows = self._delivery.close_intents(chunk_id, after=0, limit=_EVERY_ROW)
        return [replace(row, sequence=n) for n, row in enumerate(rows, start=1) if n > after][:limit]

    def close_closures(self, chunk_id: str, *, after: int, limit: int) -> list[CloseClosure]:
        if not self._numbered:
            return self._delivery.close_closures(chunk_id, after=after, limit=limit)
        rows = self._delivery.close_closures(chunk_id, after=0, limit=_EVERY_ROW)
        return [replace(row, sequence=n) for n, row in enumerate(rows, start=1) if n > after][:limit]

    def close_attempts(self, chunk_id: str, intent_id: int, *, after: int, limit: int) -> list[CloseAttempt]:
        """``intent_id`` is the intent's sequence as :meth:`close_intents` gives it."""
        if not self._numbered:
            return self._delivery.close_attempts(chunk_id, intent_id, after=after, limit=limit)
        intents = self._delivery.close_intents(chunk_id, after=0, limit=_EVERY_ROW)
        if not 1 <= intent_id <= len(intents):
            return []
        rows = self._delivery.close_attempts(chunk_id, intents[intent_id - 1].sequence, after=0, limit=_EVERY_ROW)
        numbered = [replace(row, sequence=n, intent_id=intent_id) for n, row in enumerate(rows, start=1)]
        return [row for row in numbered if row.sequence > after][:limit]

    def landing_facts(self, chunk_id: str, *, after: int, limit: int) -> list[LandingFact]:
        if not self._numbered:
            return self._delivery.landing_facts(chunk_id, after=after, limit=limit)
        rows = self._delivery.landing_facts(chunk_id, after=0, limit=_EVERY_ROW)
        return [replace(row, sequence=n) for n, row in enumerate(rows, start=1) if n > after][:limit]


@dataclass(frozen=True)
class TenantLine:
    """The line waiting to land, over every submission of the tenant: a place is judged by the submissions ahead of it,
    whosever they are, and what a reader may see of it is kept from it afterwards."""

    flows: IReadFlows
    flow_views: IReadFlowViews
    lines: FlowLineFactory


@dataclass(frozen=True)
class NarrowedChunkPorts:
    """The ports a request's chunk, queue, question, decision and flow views are assembled from, each over the
    request's projects but ``line`` and ``hidden``, which are judged over the tenant."""

    units: IHubReadUnits
    records: IReadChunkRecordRepository
    facts: IReadChunkFactsRepository
    dependencies: IReadChunkDependenciesRepository
    route: IReadChunkRouteRepository
    holders: LiveHolderReads
    artifacts: IReadChunkArtifactsRepository
    decisions: IReadChunkDecisionsRepository
    questions: IReadChunkQuestionsRepository
    runner_requeues: IReadChunkRunnerRequeuesRepository
    order: QueueOrder
    graphs: IReadGraphRepository
    urgencies: UrgencyReading
    projects: IReadProjectRepository
    repositories: IReadRepositoryRecordRepository
    repo_configs: ProjectRepoConfigs
    targets: ChunkTargets
    commit_links: ILandedCommitLinks
    runners: IReadRunnerRegistry
    work_sources: IWorkSourceRegistry
    flows: IReadFlows
    flow_views: IReadFlowViews
    node_defaults: LiveNodeDefaults
    line: TenantLine
    #: ``None`` when the request reads every project, from which nothing is hidden.
    hidden: HiddenDependencies | None


@dataclass(frozen=True)
class NarrowedReads:
    """One request's read ports over ``scope``, whose projects are where the caller holds the gate's verb.
    ``tenant_view`` is whether the caller holds the tenant-wide view, which a runner's name and a takeover command
    take."""

    scope: StoreScope
    tenant_view: bool
    units: NarrowedReadUnits
    chunks: NarrowedChunkReads
    projects: NarrowedProjectReads
    links: NarrowedLinkReads
    checks: NarrowedCheckReads
    repositories: NarrowedRepositoryReads
    work_sources: NarrowedWorkSourceReads
    forges: NarrowedForgeReads
    credentials: NarrowedCredentialReads
    runners: NarrowedRunnerNames
    urgencies: NarrowedUrgencyReads
    graphs: NarrowedGraphReads
    icons: NarrowedMarkIcons
    work_items: NarrowedWorkItemReads
    holders: NarrowedHolderReads
    contents: NarrowedWorkContents
    delivery: NarrowedDeliveryReads
    chunk_views: NarrowedChunkPorts
    findings: NarrowedFindingReads
    proposals: NarrowedProposalReads
    scopes: NarrowedScopeReads
    routines: NarrowedRoutineReads
    cadences: NarrowedCadenceReads
    runs: NarrowedRunReads


class INarrowedReadsOpener(Protocol):
    """Opens a request's narrowed reads in one tenant."""

    def open(self, projects: AllProjects | frozenset[str], *, tenant_view: bool) -> NarrowedReads:
        """The reads of ``projects``, for a caller who holds the tenant-wide view or not."""
        ...
