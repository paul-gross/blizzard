"""Configuration routes — the served document schemas, the change log, and the declarative
document: ``POST /apply`` reconciles one, ``GET /export`` writes the current one.

The reads need ``Permission.FLEET_VIEW``. An apply opens to whoever holds that anywhere, needs the verb of each change
it would make, and always writes as ``Door.APPLY``: the door is never read from the request (``bzh:config-apply``)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, cast

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError
from pydantic.json_schema import models_json_schema
from starlette.concurrency import run_in_threadpool

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.marks import IconShape
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import TENANT_AREA, Access, RequestAccess, anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import RequestTenant, tenant_bound
from winter_fleet.hub.api.cadences import cadence_shape, chore_scopes, chore_shapes, schedule_shape
from winter_fleet.hub.api.forges import delays_in, delays_out
from winter_fleet.hub.api.garden_frames import publish_applied
from winter_fleet.hub.api.narrowed import reads_of
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.api.project_params import PROJECT_REQUIRED, QueryProject
from winter_fleet.hub.api.urgency_refs import urgency_slug
from winter_fleet.hub.api.user_names import user_names
from winter_fleet.hub.auth.reach import ALL_PROJECTS, TENANT, AllProjects, Project
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.documents import ConfigDecodeError, codec_for_media_type
from winter_fleet.hub.domain.cadence.model import Cadence, CadenceEdit, Spacing
from winter_fleet.hub.domain.cadence.ports import IReadCadenceRepository
from winter_fleet.hub.domain.config.apply import (
    CADENCES_SECTION,
    PROJECTS_SECTION,
    REPOSITORIES_SECTION,
    ROUTINES_SECTION,
    SCOPES_SECTION,
    WORK_SOURCES_SECTION,
    ApplyEntryRefused,
    EntryOutcome,
)
from winter_fleet.hub.domain.config.changes import ConfigChange, IReadConfigChanges, RecordKind
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credential_resolution import FieldMovedToCredential
from winter_fleet.hub.domain.config.credentials import CredentialEdit, IReadCredentialRepository
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forge_resolution import ForgeChoice
from winter_fleet.hub.domain.config.forges import ForgeEdit, ForgeFields, ForgeId, IReadForgeRepository
from winter_fleet.hub.domain.config.landing_policies import (
    DEFAULT_LANDING_POLICY,
    POLICY_CAPABILITIES,
    landing_sort_key,
)
from winter_fleet.hub.domain.config.repositories import (
    IReadRepositoryRecordRepository,
    RepositoryDraft,
    RepositoryEdit,
    RepositoryId,
)
from winter_fleet.hub.domain.config.secrets import ISecretCatalog
from winter_fleet.hub.domain.config.work_sources import (
    IReadWorkSourceRepository,
    WorkSourceDraft,
    WorkSourceEdit,
    WorkSourceId,
)
from winter_fleet.hub.domain.config_apply.entries import (
    DeclaredCadence,
    DeclaredCredential,
    DeclaredForge,
    DeclaredRepository,
    DeclaredRoutine,
    DeclaredScope,
    DeclaredWorkSource,
    DocumentEntries,
)
from winter_fleet.hub.domain.config_apply.service import ConfigApplication
from winter_fleet.hub.domain.config_apply.verbs import Applier, ApplyVerbsNeeded
from winter_fleet.hub.domain.garden.routines import IReadRoutineRepository, IReadRoutineScopeRepository, RoutineEdit
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, ScopeEdit
from winter_fleet.hub.domain.kernel.unset import UNSET
from winter_fleet.hub.domain.operations.queue import QueuedProjects
from winter_fleet.hub.domain.projects.declarations import (
    LANDING_ORDER_FIELD,
    PROJECT_FIELD,
    REPOSITORIES_FIELD,
    REPOSITORY_BRANCHES_FIELD,
    SOURCES_FIELD,
    EntryProjectRequired,
    ProjectDeclaration,
)
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, RepositoryLink
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectEdit, ProjectId
from winter_fleet.hub.domain.urgency.declarations import (
    UrgencyDeclaration,
    UrgencyOrderWrite,
    UrgencySections,
    urgency_color,
)
from winter_fleet.hub.domain.urgency.model import Urgency, UrgencyId
from winter_fleet.hub.domain.urgency.services import UrgencyReading
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener, NarrowedReads
from winter_fleet.wire.cadence import CadenceDocument, CadenceScheduleDocument, ChoreDocument
from winter_fleet.wire.config import (
    ApplyVerbNeeded,
    CadenceEntry,
    ConfigApplyOutcome,
    ConfigApplyResponse,
    ConfigChangesPage,
    ConfigChangeView,
    ConfigDocumentV3,
    ConfigDocumentV3Export,
    ConfigDocumentV3WithGraph,
    ConfigDocumentV3WithHistory,
    CredentialEntry,
    FieldChangeView,
    ForgeEntryWithTiming,
    LandingPolicyNeedsView,
    ProjectDocument,
    RepositoryEntryV3,
    RepositoryEntryV3WithHistory,
    RoutineEntry,
    ScopeEntry,
    SettingsEntryWithGraph,
    UrgencyEntry,
    WorkSourceEntryV3,
)
from winter_fleet.wire.repository import REPOSITORY_CREDENTIAL_FIELDS
from winter_fleet.wire.routine import RoutineDocument
from winter_fleet.wire.scope import ScopeDocument
from winter_fleet.wire.urgency import UrgencyIconDocument
from winter_fleet.wire.work_source import WORK_SOURCE_CREDENTIAL_FIELDS

router = APIRouter(
    prefix="/api/config",
    tags=["config"],
    dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)],
)

#: The wire name of an outcome row for a named record that needed no write.
UNCHANGED = "unchanged"


#: The gate of each read route; the apply route's is held anywhere.
_VIEW = Depends(gate(Permission.FLEET_VIEW))

#: The largest page of the change log a caller may request.
MAX_CHANGES_LIMIT = 200


@dataclass(frozen=True)
class _KeyedRecords:
    """The tenant's slugged records a change-log row or filter is keyed by."""

    repositories: IReadRepositoryRecordRepository
    source_records: IReadWorkSourceRepository
    forge_records: IReadForgeRepository
    credentials: IReadCredentialRepository
    projects: IReadProjectRepository


@inject_sync
def _keyed_records(
    _tenant: RequestTenant,
    repositories: FromDishka[IReadRepositoryRecordRepository],
    source_records: FromDishka[IReadWorkSourceRepository],
    forge_records: FromDishka[IReadForgeRepository],
    credentials: FromDishka[IReadCredentialRepository],
    projects: FromDishka[IReadProjectRepository],
) -> _KeyedRecords:
    return _KeyedRecords(repositories, source_records, forge_records, credentials, projects)


@dataclass(frozen=True)
class _Applying:
    """The tenant's config application, who applies through it, the names a refusal may owe to a hidden record, the
    broker a committed reorder publishes the queue's change on, and the projects that change touches."""

    application: ConfigApplication
    applier: Applier
    hidden: _HiddenNames
    events: EventBroker
    queued: QueuedProjects


@dataclass(frozen=True)
class _HiddenNames:
    """Tells, for the request's span alone, whether a refused reference names a record hidden from the applier; the
    applier is answered as for a missing one."""

    access: Access
    projects: IReadProjectRepository
    targets: NarrowedReads

    def named_by(self, document: ConfigDocumentV3WithHistory, refused: ApplyEntryRefused) -> bool:
        cause = refused.cause
        if not isinstance(cause, ConfigFieldError):
            return False
        if refused.section in (SCOPES_SECTION, ROUTINES_SECTION, CADENCES_SECTION) and cause.field == PROJECT_FIELD:
            named = getattr(document, refused.section)[refused.index].project
            found = None if named is None else self.projects.resolve(named)
            return found is not None and not self.access.sees(found.project_id)
        if refused.section != PROJECTS_SECTION:
            return False
        project = document.projects[refused.index]
        if cause.field == SOURCES_FIELD:
            return any(self.targets.work_sources.hides(name) for name in project.sources or ())
        if cause.field in (REPOSITORIES_FIELD, LANDING_ORDER_FIELD, REPOSITORY_BRANCHES_FIELD):
            return any(self.targets.repositories.hides(name) for name in getattr(project, cause.field) or ())
        return False


def _link_target_projects(access: Access) -> AllProjects | frozenset[ProjectId]:
    """The projects whose linked repositories and work sources the applier may name: those they view or whose links
    they edit, or every one when they may change the tenant's repositories and work sources themselves."""
    viewed, edited = access.where(Permission.FLEET_VIEW), access.where(Permission.LINK_EDIT)
    if isinstance(viewed, AllProjects) or isinstance(edited, AllProjects):
        return ALL_PROJECTS
    if access.allows(Permission.CONFIG_EDIT, TENANT):
        return ALL_PROJECTS
    return viewed | edited


def _applier(access: Access, projects: NarrowedReads, targets: NarrowedReads) -> Applier:
    def holds(verb: Permission, project_id: ProjectId | None) -> bool:
        return access.allows(verb, TENANT if project_id is None else Project(project_id))

    return Applier(
        user_id=access.user_id,
        holds=holds,
        projects=projects.projects,
        repositories=targets.repositories,
        work_sources=targets.work_sources,
    )


@inject_sync
def _applying(
    _tenant: RequestTenant,
    access: RequestAccess,
    opener: FromDishka[INarrowedReadsOpener],
    projects: FromDishka[IReadProjectRepository],
    application: FromDishka[ConfigApplication],
    events: FromDishka[EventBroker],
    queued: FromDishka[QueuedProjects],
) -> _Applying:
    targets = reads_of(_link_target_projects(access), access, opener)
    return _Applying(
        application=application,
        applier=_applier(access, reads_of(access.seen(), access, opener), targets),
        hidden=_HiddenNames(access, projects, targets),
        events=events,
        queued=queued,
    )


@dataclass(frozen=True)
class _ExportReads:
    """Every read a config export takes of the tenant."""

    records: _KeyedRecords
    secrets: ISecretCatalog
    routines: IReadRoutineRepository
    routine_scopes: IReadRoutineScopeRepository
    cadences: IReadCadenceRepository
    scopes: IReadScopeRepository
    links: IReadProjectLinks
    urgencies: UrgencyReading


@inject_sync
def _export_reads(
    records: Annotated[_KeyedRecords, Depends(_keyed_records)],
    secrets: FromDishka[ISecretCatalog],
    routines: FromDishka[IReadRoutineRepository],
    routine_scopes: FromDishka[IReadRoutineScopeRepository],
    cadences: FromDishka[IReadCadenceRepository],
    scopes: FromDishka[IReadScopeRepository],
    links: FromDishka[IReadProjectLinks],
    urgencies: FromDishka[UrgencyReading],
) -> _ExportReads:
    return _ExportReads(records, secrets, routines, routine_scopes, cadences, scopes, links, urgencies)


#: The one document version a hub applies, exports and serves schemas for.
DOCUMENT_VERSION = 3
#: The code a document version other than :data:`DOCUMENT_VERSION` is refused under.
VERSION_RETIRED = "config_version_retired"

#: Each record kind's document entry schema.
_SCHEMAS: dict[str, type[BaseModel]] = {
    "forges": ForgeEntryWithTiming,
    "credentials": CredentialEntry,
    "work-sources": WorkSourceEntryV3,
    "repositories": RepositoryEntryV3WithHistory,
    "scopes": ScopeDocument,
    "routines": RoutineDocument,
    "cadences": CadenceDocument,
    "urgencies": UrgencyEntry,
    "settings": SettingsEntryWithGraph,
}


#: The kinds whose ``record_key`` is a repository's id, those whose is a work source's, and the kinds whose is a
#: forge's, a credential's, and a project's.
_REPOSITORY_KEYED = (
    RecordKind.REPOSITORY,
    RecordKind.PROJECT_REPOSITORY_LINK,
    RecordKind.REPOSITORY_CHECKS,
    RecordKind.LINK_CHECKS,
)
_PROJECT_KEYED = (RecordKind.PROJECT, RecordKind.WORKSPACE_CHECKS)
_WORK_SOURCE_KEYED = (RecordKind.WORK_SOURCE, RecordKind.PROJECT_SOURCE_LINK)
_FORGE_KEYED = (RecordKind.FORGE,)
_CREDENTIAL_KEYED = (RecordKind.CREDENTIAL,)


def _version_retired(loc: list[str], version: object) -> HTTPException:
    """422 on ``loc`` for a document version this hub does not read."""
    if version is None:
        msg = f"a document must name version {DOCUMENT_VERSION}"
    else:
        stated = version if isinstance(version, int) else repr(version)
        msg = f"version {stated} is not read; send a version {DOCUMENT_VERSION} document"
    return _invalid([{"loc": loc, "msg": msg, "type": VERSION_RETIRED}])


def _invalid(errors: list[dict[str, object]]) -> HTTPException:
    """422 locating each of ``errors`` inside the request."""
    return ProblemHTTPException(partial(problems.config_document_invalid_problem, errors))


def _labels(
    changes: list[ConfigChange], records: _KeyedRecords
) -> tuple[dict[tuple[RecordKind, str], str], dict[str, str]]:
    """The current slug of each slugged record a page of changes names: one read each of the repositories, the work
    sources, the forges, the credentials and the projects it keys (``bzh:bulk-reconstitution``)."""
    repository_ids = list({RepositoryId(c.record_key) for c in changes if c.record_kind in _REPOSITORY_KEYED})
    source_ids = list({WorkSourceId(c.record_key) for c in changes if c.record_kind in _WORK_SOURCE_KEYED})
    forge_ids = list(
        {ForgeId(c.record_key) for c in changes if c.record_kind in _FORGE_KEYED}
        | {
            ForgeId(value)
            for c in changes
            for d in c.diff
            if d.field == "forge"
            for value in (d.old, d.new)
            if isinstance(value, str)
        }
    )
    credential_ids = list({CredentialId(c.record_key) for c in changes if c.record_kind in _CREDENTIAL_KEYED})
    project_ids = list({ProjectId(c.record_key) for c in changes if c.record_kind in _PROJECT_KEYED})
    labels: dict[tuple[RecordKind, str], str] = {}
    for repository_id, repository in records.repositories.get_many(repository_ids).items():
        labels.update({(kind, repository_id): repository.slug for kind in _REPOSITORY_KEYED})
    for source_id, source in records.source_records.get_many(source_ids).items():
        labels.update({(kind, source_id): source.slug for kind in _WORK_SOURCE_KEYED})
    forges = records.forge_records.get_many(forge_ids)
    forge_labels = {str(forge_id): f"{forge.slug} · {forge.name}" for forge_id, forge in forges.items()}
    for forge_id, forge in forges.items():
        labels.update({(kind, str(forge_id)): forge.slug for kind in _FORGE_KEYED})
    for credential_id, credential in records.credentials.get_many(credential_ids).items():
        labels.update({(kind, str(credential_id)): credential.slug for kind in _CREDENTIAL_KEYED})
    for project_id, project in records.projects.get_many(project_ids).items():
        labels.update({(kind, project_id): project.slug for kind in _PROJECT_KEYED})
    return labels, forge_labels


def _actor_names(changes: list[ConfigChange], users: IReadUserRepository) -> dict[str, str]:
    """The display name — else the username — of each user actor a page of changes names, in one read
    (``bzh:bulk-reconstitution``); an actor that is no user is absent."""
    return user_names(users, (c.actor for c in changes))


def _view(
    change: ConfigChange,
    labels: dict[tuple[RecordKind, str], str],
    names: dict[str, str],
    forge_labels: dict[str, str],
) -> ConfigChangeView:
    assert change.id is not None
    return ConfigChangeView(
        id=change.id,
        recorded_at=iso_utc(change.recorded_at),
        actor=change.actor,
        actor_name=names.get(change.actor),
        door=change.door.value,
        record_kind=change.record_kind.value,
        record_key=change.record_key,
        record_label=labels.get((change.record_kind, change.record_key)),
        revision=change.revision,
        op=change.op.value,
        diff=[
            FieldChangeView(
                field=d.field,
                old=d.old,
                new=d.new,
                old_label=forge_labels.get(d.old) if d.field == "forge" and isinstance(d.old, str) else None,
                new_label=forge_labels.get(d.new) if d.field == "forge" and isinstance(d.new, str) else None,
            )
            for d in change.diff
        ],
        apply_id=change.apply_id,
        project_id=change.project_id,
    )


@router.get("/landing-policies", response_model=list[LandingPolicyNeedsView], dependencies=[_VIEW])
def list_landing_policies() -> list[LandingPolicyNeedsView]:
    """Every landing policy with the forge capabilities it requires and the ones it uses, each sorted."""
    return [
        LandingPolicyNeedsView(policy=policy, requires=sorted(needs.requires), uses=sorted(needs.uses))
        for policy, needs in POLICY_CAPABILITIES.items()
    ]


@router.get("/schema/{kind}", dependencies=[_VIEW])
def get_schema(kind: str, version: Annotated[int, Query(ge=1)] = DOCUMENT_VERSION) -> dict[str, object]:
    """The JSON Schema of a record kind's version-3 document entry; 404 for a kind with none, and 422
    `config_version_retired` for any other `version`."""
    if version != DOCUMENT_VERSION:
        raise _version_retired(["query", "version"], version)
    model = _SCHEMAS.get(kind)
    if model is None:
        raise ProblemHTTPException(
            partial(problems_admin.config_schema_not_found_problem, f"no document schema for {kind!r}")
        )
    return model.model_json_schema()


@router.get("/changes", response_model=ConfigChangesPage, dependencies=[_VIEW])
@inject_sync
def list_changes(
    changes: FromDishka[IReadConfigChanges],
    records: Annotated[_KeyedRecords, Depends(_keyed_records)],
    users: FromDishka[IReadUserRepository],
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CHANGES_LIMIT)] = 50,
    record_kind: RecordKind | None = None,
    record_key: str | None = None,
    project: QueryProject = None,
) -> ConfigChangesPage:
    """The change log newest-first, keyset-paged on `id`: pass the page's `next_before` as
    `before` for the next. Optionally narrowed to one `record_kind` and `record_key` — for a project or a repository
    the record's id or slug — and to the changes concerning one `project` (its id or slug; 422 when the tenant holds
    no such project)."""
    rows = changes.page(
        before=before,
        limit=limit + 1,
        record_kind=record_kind,
        record_key=_key_of(record_kind, record_key, records),
        project_id=project,
    )
    page = rows[:limit]
    labels, forge_labels = _labels(page, records)
    names = _actor_names(page, users)
    return ConfigChangesPage(
        changes=[_view(c, labels, names, forge_labels) for c in page],
        next_before=page[-1].id if len(rows) > limit else None,
        total=changes.count(
            record_kind=record_kind, record_key=_key_of(record_kind, record_key, records), project_id=project
        ),
    )


def _key_of(kind: RecordKind | None, key: str | None, records: _KeyedRecords) -> str | None:
    """The stored key a change-log filter names: the id of the project, repository, work source, forge or credential an
    id or slug resolves to; the value as given when it resolves to none (so the page is empty) or the kind is keyed by
    its name."""
    if key is None:
        return None
    if kind in _PROJECT_KEYED:
        found = records.projects.resolve(key)
        return key if found is None else found.project_id
    if kind in _REPOSITORY_KEYED:
        repository = records.repositories.resolve(key)
        return key if repository is None else repository.repository_id
    if kind in _WORK_SOURCE_KEYED:
        source = records.source_records.resolve(key)
        return key if source is None else source.work_source_id
    if kind in _FORGE_KEYED:
        forge = records.forge_records.resolve(key)
        return key if forge is None else forge.forge_id
    if kind in _CREDENTIAL_KEYED:
        credential = records.credentials.resolve(key)
        return key if credential is None else credential.credential_id
    return key


def _entries(document: ConfigDocumentV3WithGraph) -> DocumentEntries:
    """The domain's entries from a validated document: each entry's create fields, a sparse edit of only the
    fields the entry states (``model_fields_set``), and the forge and credential it names."""
    sources: list[DeclaredWorkSource] = []
    for entry in document.work_sources:
        stated = {name: getattr(entry, name) for name in entry.model_fields_set if name != "slug"}
        reference = stated.pop("forge", UNSET)
        credential = stated.pop("credential", None)
        sources.append(
            DeclaredWorkSource(
                slug=entry.slug,
                name=entry.name,
                draft=WorkSourceDraft(
                    provider=entry.provider,
                    locator=entry.locator,
                    annotate=entry.annotate,
                    held_for_seconds=entry.held_for_seconds,
                    timeout_seconds=entry.timeout_seconds,
                ),
                edit=WorkSourceEdit(**stated),
                forge=ForgeChoice(forge=reference),
                credential=UNSET if credential is None else credential,
            )
        )
    repositories: list[DeclaredRepository] = []
    for repo in document.repositories:
        stated = {name: getattr(repo, name) for name in repo.model_fields_set if name != "slug"}
        reference = stated.pop("forge", UNSET)
        credential = stated.pop("credential", UNSET)
        policy = repo.landing_policy
        if "landing_policy" in stated:
            stated["landing_policy"] = policy
        repositories.append(
            DeclaredRepository(
                slug=repo.slug,
                name=repo.name,
                draft=RepositoryDraft(
                    owner=repo.owner,
                    repo=repo.repo,
                    base_branch=repo.base_branch,
                    landing_policy=policy or DEFAULT_LANDING_POLICY,
                    history=repo.history,
                    allow_no_ci=repo.allow_no_ci,
                    park_timeout_hours=repo.park_timeout_hours,
                    no_ci_grace_seconds=repo.no_ci_grace_seconds,
                ),
                edit=RepositoryEdit(**stated),
                forge=ForgeChoice(forge=reference),
                credential=credential,
            )
        )
    credentials = tuple(
        DeclaredCredential(
            slug=entry.slug,
            name=entry.name,
            forge=entry.forge,
            binding=entry.binding,
            secret=entry.secret,
            settings=entry.settings,
            edit=CredentialEdit(
                **{
                    _CREDENTIAL_EDIT_FIELDS[name]: getattr(entry, name)
                    for name in entry.model_fields_set
                    if name in _CREDENTIAL_EDIT_FIELDS
                }
            ),
        )
        for entry in document.credentials
    )
    scopes = [
        DeclaredScope(
            name=scope.slug,
            description=scope.description,
            edit=ScopeEdit(
                **{name: getattr(scope, name) for name in scope.model_fields_set if name not in ("slug", "project")}
            ),
            project=scope.project,
        )
        for scope in document.scopes
    ]
    routines: list[DeclaredRoutine] = []
    for routine in document.routines:
        not_edits: set[str] = {"scopes", "project", "default_urgency"}
        stated = {name: getattr(routine, name) for name in routine.model_fields_set if name not in not_edits}
        routines.append(
            DeclaredRoutine(
                slug=routine.slug,
                name=routine.name,
                graph_name=routine.graph_name,
                default_scope_slug=routine.default_scope_slug,
                default_model=routine.default_model,
                default_effort=routine.default_effort,
                default_harnesses=routine.default_harnesses,
                default_urgency=routine.default_urgency if "default_urgency" in routine.model_fields_set else UNSET,
                edit=RoutineEdit(**stated),
                project=routine.project,
                scopes=routine.scopes if "scopes" in routine.model_fields_set else None,
            )
        )
    return DocumentEntries(
        cadences=tuple(_declared_cadence(entry) for entry in document.cadences),
        secrets=tuple(document.secrets),
        forges=tuple(
            DeclaredForge(
                slug=f.slug,
                name=f.name,
                kind=f.kind,
                fields=ForgeFields(
                    f.api_base,
                    f.web_base,
                    f.rate_reserve_watching_pct,
                    f.rate_reserve_sweeping_pct,
                    f.attempt_timeout_seconds,
                    delays_in(f.retry_delays_seconds),
                ),
                edit=_forge_edit(f),
            )
            for f in document.forges
        ),
        credentials=credentials,
        work_sources=tuple(sources),
        repositories=tuple(repositories),
        projects=tuple(_project_declaration(entry) for entry in document.projects),
        urgencies=_urgency_sections(document),
        scopes=tuple(scopes),
        routines=tuple(routines),
    )


#: Each credential entry field a stored credential's sparse edit takes, with the :class:`CredentialEdit` field it sets;
#: a ``name`` stated ``null`` is left as stored.
_CREDENTIAL_EDIT_FIELDS = {"name": "name", "secret": "secret_name", "settings": "settings"}


def _declared_cadence(entry: CadenceEntry) -> DeclaredCadence:
    """A cadence entry's create shape and the sparse edit of what it states; a ``name`` stated ``null`` is left as
    stored, as one the entry omits is."""
    stated = entry.model_fields_set
    return DeclaredCadence(
        shape=cadence_shape(entry),
        edit=CadenceEdit(
            name=entry.name if "name" in stated and entry.name is not None else UNSET,
            schedule=schedule_shape(entry.schedule) if "schedule" in stated else UNSET,
            spacing=entry.spacing if "spacing" in stated else UNSET,
            anchor=entry.anchor if "anchor" in stated else UNSET,
            chores=chore_shapes(entry.chores) if "chores" in stated else UNSET,
        ),
        project=entry.project,
        chore_urgencies=tuple(chore.urgency for chore in entry.chores),
    )


def _urgency_sections(document: ConfigDocumentV3WithGraph) -> UrgencySections:
    """The urgency sections as the document states them: each entry's fields it states, the order when stated, and
    the default when the settings state one."""
    urgencies: list[UrgencyDeclaration] = []
    for entry in document.urgencies:
        stated = entry.model_fields_set
        icon = entry.icon
        urgencies.append(
            UrgencyDeclaration(
                slug=entry.slug,
                name=entry.name if "name" in stated else UNSET,
                color=entry.color if "color" in stated else UNSET,
                emoji=entry.emoji if "emoji" in stated else UNSET,
                icon=(None if icon is None else IconShape(icon.media_type, icon.data)) if "icon" in stated else UNSET,
            )
        )
    settings = document.settings
    return UrgencySections(
        urgencies=tuple(urgencies),
        order=None if document.urgency_order is None else tuple(document.urgency_order),
        default_urgency=settings.default_urgency
        if settings is not None and "default_urgency" in settings.model_fields_set
        else UNSET,
        default_graph=settings.default_graph
        if settings is not None and "default_graph" in settings.model_fields_set
        else UNSET,
    )


def _project_declaration(entry: ProjectDocument) -> ProjectDeclaration:
    stated = entry.model_fields_set
    edit: dict[str, Any] = {}
    if "name" in stated and entry.name is not None:
        edit["name"] = entry.name
    if "description" in stated:
        edit["description"] = entry.description
    if "color" in stated:
        edit["color"] = entry.color
    return ProjectDeclaration(
        slug=entry.slug,
        edit=ProjectEdit(**edit),
        sources=tuple(entry.sources) if "sources" in stated else None,
        repositories=tuple(entry.repositories) if "repositories" in stated else None,
        landing_order=tuple(entry.landing_order) if entry.landing_order is not None else None,
        repository_branches=dict(entry.repository_branches) if entry.repository_branches is not None else None,
    )


def _outcome(outcome: EntryOutcome) -> ConfigApplyOutcome:
    return ConfigApplyOutcome(
        kind=outcome.kind.value,
        key=outcome.key,
        op=outcome.op.value if outcome.op is not None else UNCHANGED,
        diff=[FieldChangeView(field=d.field, old=d.old, new=d.new) for d in outcome.diff],
    )


def _refusal(exc: ApplyEntryRefused) -> HTTPException:
    """422 naming the entry (and field) for an invalid entry or unavailable secret; 409 for a conflict."""
    cause = exc.cause
    if isinstance(cause, EntryProjectRequired):
        return _invalid(
            [
                {
                    "loc": ["body", exc.section, exc.index, cause.field],
                    "msg": cause.message,
                    "type": PROJECT_REQUIRED,
                    "projects": [
                        {"project_id": project.project_id, "slug": project.slug, "name": project.name}
                        for project in cause.projects
                    ],
                }
            ]
        )
    if isinstance(cause, ConfigFieldError):
        loc: list[str | int] = ["body", exc.section, exc.index]
        if cause.field:
            loc.append(cause.field)
        return _invalid([{"loc": loc, "msg": cause.message, "type": cause.code}])
    return ProblemHTTPException(partial(problems.config_apply_conflict_problem, f"{exc.section}[{exc.index}]: {cause}"))


def _verbs_needed(exc: ApplyVerbsNeeded) -> ProblemHTTPException:
    """403 listing the verbs ``exc`` found the applier to lack."""
    needed = [
        ApplyVerbNeeded(section=n.section, key=n.key, verb=str(n.verb), area=n.project or TENANT_AREA)
        for n in exc.needed
    ]
    return ProblemHTTPException(partial(problems.apply_verbs_needed_problem, needed))


def _document(body: bytes, content_type: str | None) -> ConfigDocumentV3WithGraph:
    codec = codec_for_media_type(content_type or "")
    if codec is None:
        raise ProblemHTTPException(
            partial(
                problems.config_media_type_unsupported_problem,
                f"unsupported content type {content_type!r}; send a YAML, JSON or TOML document",
            )
        )
    try:
        mapping = codec.decode(body)
    except ConfigDecodeError as exc:
        raise _invalid(
            [{"loc": ["body"], "msg": exc.problem, "type": "value_error", "line": exc.line, "column": exc.column}]
        ) from exc
    version = mapping.get("version")
    if version != DOCUMENT_VERSION:
        raise _version_retired(["body", "version"], version)
    _refuse_moved_to_credential(mapping)
    try:
        return ConfigDocumentV3WithGraph.model_validate(mapping)
    except ValidationError as exc:
        raise _invalid(
            [{"loc": ["body", *e["loc"]], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        ) from exc


#: The secret field each record section's entries once named a secret by, which the credential now carries.
_CREDENTIAL_FIELDS = {
    WORK_SOURCES_SECTION: WORK_SOURCE_CREDENTIAL_FIELDS,
    REPOSITORIES_SECTION: REPOSITORY_CREDENTIAL_FIELDS,
}


def _refuse_moved_to_credential(mapping: Mapping[str, object]) -> None:
    """422 ``field_moved_to_credential`` at the first work-source or repository entry sending a secret field the
    credential it acts with carries, ahead of the document's other validation."""
    for section, fields in _CREDENTIAL_FIELDS.items():
        entries = mapping.get(section)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(cast(list[object], entries)):
            if not isinstance(entry, dict):
                continue
            sent = [name for name in fields if name in cast(dict[str, object], entry)]
            if sent:
                raise _refusal(ApplyEntryRefused(section, index, FieldMovedToCredential(sent[0])))


def _apply(
    document: ConfigDocumentV3WithGraph,
    access: Access,
    applying: _Applying,
    *,
    dry_run: bool,
) -> ConfigApplyResponse:
    try:
        applied = applying.application.apply(_entries(document), applier=applying.applier, dry_run=dry_run)
    except ApplyVerbsNeeded as exc:
        raise access.refusing(_verbs_needed(exc), exc.needed[0].verb) from exc
    except ApplyEntryRefused as exc:
        refusal = _refusal(exc)
        raise (access.refusing(refusal) if applying.hidden.named_by(document, exc) else refusal) from exc
    for write in applied.committed:
        if isinstance(write.record, UrgencyOrderWrite):
            # The apply has committed; a reordered set moves the queue's claim order as the reorder routes do.
            applying.events.publish_queue_changed(applying.queued.moved_by(write.record.move))
    publish_applied(applying.events, applied.committed, by=access.identity.username)
    return ConfigApplyResponse(
        dry_run=dry_run, apply_id=applied.apply_id, outcomes=[_outcome(o) for o in applied.outcomes]
    )


_APPLY_BODY = {
    "required": True,
    "content": {
        media_type: {
            "schema": {
                "anyOf": [
                    {"$ref": "#/components/schemas/ConfigDocumentV3"},
                    {"$ref": "#/components/schemas/ConfigDocumentV3WithHistory"},
                    {"$ref": "#/components/schemas/ConfigDocumentV3WithGraph"},
                ]
            }
        }
        for media_type in ("application/yaml", "application/json", "application/toml")
    },
}


def install_config_request_schemas(app: FastAPI) -> None:
    """Publish the legacy request shape alongside the later ones, which a route's response already declares."""
    original: Callable[[], dict[str, Any]] = app.openapi

    def openapi() -> dict[str, Any]:
        spec = original()
        _, definitions = models_json_schema(
            [(ConfigDocumentV3, "validation")], ref_template="#/components/schemas/{model}"
        )
        schemas = spec["components"]["schemas"]
        for model in (ConfigDocumentV3, RepositoryEntryV3):
            schemas[model.__name__] = definitions["$defs"][model.__name__]
        return spec

    app.openapi = openapi


@router.post(
    "/apply",
    response_model=ConfigApplyResponse,
    openapi_extra={"requestBody": _APPLY_BODY},
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
async def apply_config(
    request: Request,
    access: RequestAccess,
    applying: Annotated[_Applying, Depends(_applying)],
    dry_run: bool = False,
) -> ConfigApplyResponse:
    """Reconcile a version-3 YAML, JSON or TOML document in one transaction, which a dry run rolls back; 422
    `config_version_retired` for any other version or none. Each change needs its own verb: 403 `apply-verbs-needed`
    lists those the caller lacks, or only the tenant's own entries closed to them when the rest cannot be planned. A
    project, repository or work source hidden from the caller answers as one that does not exist.
    See the [config documents guide](https://github.com/c5xlabs/winter-fleet/blob/master/docs/deployment/config-documents.md)."""
    document = _document(await request.body(), request.headers.get("content-type"))
    return await run_in_threadpool(_apply, document, access, applying, dry_run=dry_run)


@router.get("/export/complete", response_model=ConfigDocumentV3WithGraph, dependencies=[_VIEW])
def export_config_complete(
    reads: Annotated[_ExportReads, Depends(_export_reads)], version: Annotated[int, Query(ge=1)] = DOCUMENT_VERSION
) -> ConfigDocumentV3WithGraph:
    """Every project with its standing links, every live urgency — an icon as its media type and base64 bytes — in
    order with the tenant's default, every active forge, every active, non-built-in work source and
    repository, and every active scope, routine (its linked scope set included), and cadence named in its project by
    slug, with every field, every active secret name, and every active credential — and each retired one a work source
    or repository names, so the document applies — as a version-3 document that applies back as a no-op. Each work
    source and repository names the credential it acts with by slug. Retired records are left out, since applying one
    would enable it. 422 `config_version_retired` for any `version` but 3."""
    if version != DOCUMENT_VERSION:
        raise _version_retired(["query", "version"], version)
    records = reads.records
    retired = reads.secrets.retired_names()
    projects = records.projects.list_all()
    slug_of: dict[str, str] = {project.project_id: project.slug for project in projects}
    live_routines = [
        r for r in sorted(reads.routines.list_all(), key=lambda r: (slug_of[r.project_id], r.slug)) if not r.retired
    ]
    scope_links = reads.routine_scopes.list_scopes_for([r.routine_id for r in live_routines])
    live_cadences = sorted(
        (c for c in reads.cadences.list_all() if not c.retired), key=lambda c: (slug_of[c.project_id], c.slug)
    )
    sources = records.source_records.list_all(include_retired=False)
    repositories = records.repositories.list_all(include_retired=False)
    held_credentials = records.credentials.list_all(include_retired=True)
    credential_slugs = {c.credential_id: c.slug for c in held_credentials}
    named_credentials = {r.fields.credential_id for r in (*sources, *repositories)}
    forges = records.forge_records.get_many(
        list(
            {r.fields.forge_id for r in sources}
            | {r.fields.forge_id for r in repositories}
            | {c.fields.forge_id for c in held_credentials if not c.retired}
        )
    )
    repository_slugs = {r.repository_id: r.slug for r in records.repositories.list_all(include_retired=True)}
    source_slugs = {r.work_source_id: r.slug for r in records.source_records.list_all(include_retired=True)}
    project_ids = [project.project_id for project in projects]
    source_links = reads.links.sources_of_projects(project_ids)
    repository_links = reads.links.repositories_of_projects(project_ids)
    live_urgencies = reads.urgencies.ordered()
    icons = reads.urgencies.icons()
    urgencies = reads.urgencies.by_id()
    settings = reads.urgencies.settings()
    return ConfigDocumentV3WithGraph(
        version=DOCUMENT_VERSION,
        urgencies=[
            UrgencyEntry(
                slug=u.slug,
                name=u.name,
                color=urgency_color(u),
                emoji=u.emoji,
                icon=None
                if (icon := icons.get(u.urgency_id)) is None
                else UrgencyIconDocument(media_type=icon.media_type.value, data=icon.encoded),
            )
            for u in live_urgencies
        ],
        urgency_order=[u.slug for u in live_urgencies],
        settings=SettingsEntryWithGraph(
            default_urgency=urgencies[settings.default_urgency_id].slug, default_graph=settings.default_graph
        ),
        projects=[
            ProjectDocument(
                slug=project.slug,
                name=project.name,
                description=project.description,
                color=project.color,
                sources=sorted(source_slugs[link.work_source_id] for link in source_links.get(project.project_id, [])),
                repositories=sorted(
                    repository_slugs[link.repository_id] for link in repository_links.get(project.project_id, [])
                ),
                landing_order=_landing_order(repository_links.get(project.project_id, []), repository_slugs),
                repository_branches=_repository_branches(
                    repository_links.get(project.project_id, []), repository_slugs
                ),
            )
            for project in projects
        ],
        secrets=[s.name for s in reads.secrets.list_all() if s.name not in retired],
        scopes=[
            ScopeEntry(slug=s.slug, description=s.description, project=slug_of[s.project_id])
            for s in sorted(reads.scopes.list_all(), key=lambda s: (slug_of[s.project_id], s.slug))
            if not s.retired
        ],
        routines=[
            RoutineEntry(
                slug=r.slug,
                name=r.name,
                graph_name=r.graph_name,
                default_scope_slug=r.default_scope_slug,
                default_model=r.default_model,
                default_effort=r.default_effort,
                default_harnesses=r.default_harnesses,
                default_urgency=urgency_slug(r.default_urgency_id, urgencies),
                scopes=scope_links[r.routine_id],
                project=slug_of[r.project_id],
            )
            for r in live_routines
        ],
        cadences=[_cadence_entry(c, slug_of[c.project_id], urgencies) for c in live_cadences],
        forges=[
            ForgeEntryWithTiming(
                slug=f.slug,
                name=f.name,
                kind=f.kind,
                api_base=f.fields.api_base,
                web_base=f.fields.web_base,
                rate_reserve_watching_pct=f.fields.rate_reserve_watching_pct,
                rate_reserve_sweeping_pct=f.fields.rate_reserve_sweeping_pct,
                attempt_timeout_seconds=f.fields.attempt_timeout_seconds,
                retry_delays_seconds=delays_out(f.fields.retry_delays_seconds),
            )
            for f in records.forge_records.list_all(include_retired=False)
        ],
        credentials=[
            CredentialEntry(
                slug=c.slug,
                name=c.name,
                forge=forges[c.fields.forge_id].slug,
                binding=c.fields.binding,
                secret=c.fields.secret_name,
                settings=dict(c.fields.settings),
            )
            for c in sorted(held_credentials, key=lambda c: c.slug)
            if not c.retired or c.credential_id in named_credentials
        ],
        work_sources=[
            WorkSourceEntryV3(
                slug=r.slug,
                name=r.name,
                provider=r.fields.provider,
                locator=r.fields.locator,
                forge=forges[r.fields.forge_id].slug,
                annotate=r.fields.annotate,
                credential=credential_slugs[r.fields.credential_id],
                held_for_seconds=r.fields.held_for_seconds,
                timeout_seconds=r.fields.timeout_seconds,
            )
            for r in sources
        ],
        repositories=[
            RepositoryEntryV3WithHistory(
                slug=r.slug,
                name=r.name,
                forge=forges[r.fields.forge_id].slug,
                owner=r.fields.owner,
                repo=r.fields.repo,
                base_branch=r.fields.base_branch,
                credential=credential_slugs[r.fields.credential_id],
                landing_policy=r.fields.landing_policy,
                history=r.fields.history,
                allow_no_ci=r.fields.allow_no_ci,
                park_timeout_hours=r.fields.park_timeout_hours,
                no_ci_grace_seconds=r.fields.no_ci_grace_seconds,
            )
            for r in repositories
        ],
    )


@router.get("/export/full", response_model=ConfigDocumentV3WithHistory, dependencies=[_VIEW])
def export_config_full(
    reads: Annotated[_ExportReads, Depends(_export_reads)], version: Annotated[int, Query(ge=1)] = DOCUMENT_VERSION
) -> ConfigDocumentV3WithHistory:
    """Export the document without the default graph, which a released client reading this route refuses."""
    data = export_config_complete(reads, version).model_dump(exclude={"settings": {"default_graph"}})
    return ConfigDocumentV3WithHistory.model_validate(data)


@router.get("/export", response_model=ConfigDocumentV3Export, dependencies=[_VIEW])
def export_config(
    reads: Annotated[_ExportReads, Depends(_export_reads)], version: Annotated[int, Query(ge=1)] = DOCUMENT_VERSION
) -> ConfigDocumentV3Export:
    """Export the legacy document representation, without the settings older clients do not know: repository history
    requirements and no-CI graces, forge call timing, and the default graph."""
    data = export_config_complete(reads, version).model_dump(
        exclude={
            "settings": {"default_graph"},
            "repositories": {"__all__": {"history", "no_ci_grace_seconds"}},
            "forges": {"__all__": {"attempt_timeout_seconds", "retry_delays_seconds"}},
        }
    )
    return ConfigDocumentV3Export.model_validate(data)


def _landing_order(links: list[RepositoryLink], slugs: Mapping[RepositoryId, str]) -> list[str] | None:
    """The slugs of the repositories ``links`` rank, in landing order; ``None`` when they rank none."""
    ranked = sorted(
        (link for link in links if link.position is not None),
        key=lambda link: landing_sort_key(link.position, slugs[link.repository_id]),
    )
    return [slugs[link.repository_id] for link in ranked] or None


def _repository_branches(links: list[RepositoryLink], slugs: Mapping[RepositoryId, str]) -> dict[str, str] | None:
    """Each repository slug ``links`` name their own base branch for, mapped to that branch; ``None`` when every link
    inherits."""
    return {
        slugs[link.repository_id]: link.base_branch
        for link in sorted(links, key=lambda link: slugs[link.repository_id])
        if link.base_branch is not None
    } or None


def _spacing(spacing: Spacing) -> str:
    """``spacing`` written in its largest whole unit."""
    for unit, minutes in (("d", 24 * 60), ("h", 60)):
        if spacing.minutes % minutes == 0:
            return f"{spacing.minutes // minutes}{unit}"
    return f"{spacing.minutes}m"


def _cadence_entry(cadence: Cadence, project: str, urgencies: Mapping[UrgencyId, Urgency]) -> CadenceEntry:
    """``cadence`` as the entry that declares it, every field written."""
    rhythm = cadence.rhythm
    return CadenceEntry(
        slug=cadence.slug,
        name=cadence.name,
        schedule=None
        if rhythm.schedule is None
        else CadenceScheduleDocument(cron=rhythm.schedule.cron, zone=rhythm.schedule.zone),
        spacing=None if rhythm.spacing is None else _spacing(rhythm.spacing),
        anchor=rhythm.anchor,
        chores=[
            ChoreDocument(
                key=chore.key,
                routine=chore.spec.routine_slug,
                scopes=chore_scopes(chore),
                mode=chore.spec.mode,
                note=chore.spec.note,
                promote=chore.spec.promote,
                urgency=urgency_slug(chore.spec.urgency_id, urgencies),
            )
            for chore in cadence.chores
        ],
        project=project,
    )


def _forge_edit(entry: ForgeEntryWithTiming) -> ForgeEdit:
    """A forge entry's stated fields as a sparse edit, its retry waits as the tuple the record holds."""
    stated = {name: getattr(entry, name) for name in entry.model_fields_set if name != "kind"}
    if "retry_delays_seconds" in stated:
        stated["retry_delays_seconds"] = delays_in(entry.retry_delays_seconds)
    return ForgeEdit(**stated)
