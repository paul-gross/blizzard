"""Declarative apply — a document reconciled against the stored records (``bzh:config-apply``).

An apply is a door and not an owner: it decides, per named record, the same creates, edits and enables the
per-kind verbs decide, and hands the whole ordered plan to :class:`IConfigApplyWriter` to commit as one
transaction. It never retires a record the document leaves out. A record the document omits a field of keeps
that field (sparse merge, ``bzh:configured-record``); a record that already stands as declared writes nothing.

A section of a kind owned by a package that builds on this one — the ``projects`` section, and the ``urgencies``,
``urgency_order`` and ``settings`` sections — is planned by its owner and handed in already planned; the projects'
writes commit after the repositories, then the urgency sections', both before the scopes."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from blizzard.foundation.roles import domain_model
from blizzard.hub.domain.config.changes import (
    ChangeContext,
    ChangeOp,
    ConfigChange,
    FieldChange,
    RecordKind,
    RecordState,
)
from blizzard.hub.domain.config.credential_naming import CredentialId, credential_lock
from blizzard.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialDraft,
    CredentialEdit,
    binding_named,
    require_declarable_credential,
)
from blizzard.hub.domain.config.errors import ConfigFieldError
from blizzard.hub.domain.config.forges import (
    ConfiguredForge,
    ForgeEdit,
    ForgeFields,
    ForgeId,
    ForgeKindImmutable,
    canonical_fields,
    forge_lock,
    merge,
)
from blizzard.hub.domain.config.records import (
    ConfiguredRecord,
    NamedRetirableConfiguredRecord,
    SluggedRetirableConfiguredRecord,
)
from blizzard.hub.domain.config.repositories import (
    ConfiguredRepository,
    RepositoryEdit,
    RepositoryFields,
    RepositoryId,
)
from blizzard.hub.domain.config.secrets import secret_lock
from blizzard.hub.domain.config.work_sources import (
    BuiltInWorkSource,
    ConfiguredWorkSource,
    WorkSourceEdit,
    WorkSourceFields,
    WorkSourceId,
)
from blizzard.hub.domain.kernel.locks import LockKey
from blizzard.hub.domain.kernel.transactions import LockedTransaction

PROJECTS_SECTION = "projects"
SECRETS_SECTION = "secrets"
FORGES_SECTION = "forges"
CREDENTIALS_SECTION = "credentials"
WORK_SOURCES_SECTION = "work_sources"
REPOSITORIES_SECTION = "repositories"
SCOPES_SECTION = "scopes"
ROUTINES_SECTION = "routines"
CADENCES_SECTION = "cadences"
URGENCIES_SECTION = "urgencies"
URGENCY_ORDER_SECTION = "urgency_order"
SETTINGS_SECTION = "settings"


class SecretNotActive(ConfigFieldError):
    """A secret the document lists is missing or retired; the entry itself is the location, so no field is named."""

    def __init__(self, secret: str, *, retired: bool) -> None:
        super().__init__("", f"secret {secret} is {'retired' if retired else 'unknown'}")


class ApplyEntryRefused(Exception):
    """The apply is refused at one document entry; ``cause`` is the refusal the per-kind verb would raise."""

    def __init__(self, section: str, index: int, cause: Exception) -> None:
        super().__init__(f"{section}[{index}]: {cause}")
        self.section = section
        self.index = index
        self.cause = cause


@domain_model
@dataclass(frozen=True)
class WorkSourceDeclaration:
    """A work source the document names by slug: its create fields, the display name it states (``None`` leaves a
    stored record's, and a new one's is the slug), the sparse edit of only the fields it states, and the id a record
    the document creates takes — minted at the edge, so the projects section can link to it."""

    slug: str
    name: str | None
    fields: WorkSourceFields
    edit: WorkSourceEdit
    work_source_id: WorkSourceId

    @property
    def key(self) -> str:
        return self.slug


@domain_model
@dataclass(frozen=True)
class RepositoryDeclaration:
    """A repository the document names by slug: its create fields, the display name it states (``None`` leaves a stored
    record's, and a new one's is the slug), the sparse edit of only the fields it states, and the id a record the
    document creates takes — minted at the edge, so the projects section can link to it."""

    slug: str
    name: str | None
    fields: RepositoryFields
    edit: RepositoryEdit
    repository_id: RepositoryId

    @property
    def key(self) -> str:
        return self.slug


@domain_model
@dataclass(frozen=True)
class ForgeDeclaration:
    slug: str
    name: str | None
    kind: str
    fields: ForgeFields
    edit: ForgeEdit
    forge_id: ForgeId


@domain_model
@dataclass(frozen=True)
class CredentialDeclaration:
    """A credential the document names by slug: its create fields on the forge the edge resolved, the sparse edit of
    only the fields it states, and the id a credential the document creates takes — minted at the edge, so the
    referrer entries can name it."""

    draft: CredentialDraft
    edit: CredentialEdit
    credential_id: CredentialId

    @property
    def slug(self) -> str:
        return self.draft.slug


@domain_model
@dataclass(frozen=True)
class DeclaredOldField:
    """A referrer entry's old secret field — ``secret_name`` of a repository, ``secret`` of a work source — that
    resolves, inside the apply's unit, to the ``github.token`` credential reading ``secret_name`` on ``forge_id``. The
    entry is at ``section`` and ``index``, and ``planned`` is the credential its write names: the one acting as that
    authority when the edge read it, else a fresh id for the one the apply creates. ``record`` labels the entry's
    record as its door's warnings do — ``None`` when the entry names a credential, so the field answers nothing."""

    section: str
    index: int
    field: str
    forge_id: ForgeId
    secret_name: str
    planned: CredentialId
    record: str | None = None

    def locks(self) -> list[LockKey]:
        """The keys resolving it relies on: the forge's, the secret's and the planned credential's."""
        return [forge_lock(self.forge_id), secret_lock(self.secret_name), credential_lock(self.planned)]


@domain_model
@dataclass(frozen=True)
class UrgencyReferenceGuard:
    """A stored urgency the write of the entry at ``section`` and ``index`` newly names, at the revision the plan read
    it at; the writer refuses the entry as stale once that revision has moved, as a retire moves it."""

    section: str
    index: int
    urgency_id: str
    slug: str
    revision: int


@domain_model
@dataclass(frozen=True)
class DeclaredReferences:
    """What an entry's reference checks read: every ``(project id, slug)`` of a scope stored or declared in the
    document, the graph names that resolve to an enabled graph, and each stored routine's linked scope set by its
    ``(project id, name)``."""

    scopes: frozenset[tuple[str, str]] = frozenset()
    enabled_graphs: frozenset[str] = frozenset()
    linked_scopes: Mapping[tuple[str, str], tuple[str, ...]] = field(
        default_factory=dict[tuple[str, str], tuple[str, ...]]
    )


class RecordDeclaration(Protocol):
    """An entry of a kind owned outside this package: the ``key`` its stored record is found by, its reference
    ``check``, the record it ``create``s, the sparse edit of the fields it states (``edit_record``), and any write
    that ``settle``s the record afterwards."""

    @property
    def handle(self) -> str:
        """The slug or name the document entry is keyed by."""
        ...

    @property
    def key(self) -> tuple[str, str]:
        """The ``(project id, handle)`` that tells the entry's record apart from every other of its kind."""
        ...

    def check(self, refs: DeclaredReferences, stored: NamedRetirableConfiguredRecord | None) -> None:
        """:class:`ConfigFieldError` naming the field whose reference does not resolve."""
        ...

    def create(self, ctx: ChangeContext, *, at: datetime) -> tuple[NamedRetirableConfiguredRecord, ConfigChange]: ...

    def edit_record(
        self, record: NamedRetirableConfiguredRecord, ctx: ChangeContext, *, at: datetime
    ) -> tuple[NamedRetirableConfiguredRecord, ConfigChange] | None:
        """Apply the entry's sparse edit to the stored ``record``."""
        ...

    def settle(
        self, record: NamedRetirableConfiguredRecord, refs: DeclaredReferences, ctx: ChangeContext, *, at: datetime
    ) -> tuple[NamedRetirableConfiguredRecord, ConfigChange] | None: ...


@domain_model
@dataclass(frozen=True)
class PlannedWrite:
    """One record write the apply will commit: the record after the write, the
    revision it moves from (``None`` for a create) and the change row committed beside it."""

    section: str
    index: int
    record: ConfiguredRecord
    from_revision: int | None
    change: ConfigChange
    #: The refusal the write earns for the forge and secret it names, judged under the apply's keys; the writer raises
    #: it where the write would run.
    verdict: ConfigFieldError | None = None


@domain_model
@dataclass(frozen=True)
class PlannedPosition:
    """One landing-order fact the apply will commit for a project's repository link, after every record write: the
    link's new ``position`` — ``None`` for unranked — set at ``at`` by ``by``, landing only while the project's
    landing-order sequence stands at ``from_seq``, the one it was planned on. A position is no revision of the link,
    so it carries no change row."""

    section: str
    index: int
    project_id: str
    repository_id: str
    position: float | None
    from_seq: int
    at: datetime
    by: str


@domain_model
@dataclass(frozen=True)
class EntryOutcome:
    """One outcome row: a change written, or ``op=None`` for a named record that needed none."""

    kind: RecordKind
    key: str
    op: ChangeOp | None
    diff: tuple[FieldChange, ...] = ()


@domain_model
@dataclass(frozen=True)
class ApplyPlan:
    writes: tuple[PlannedWrite, ...] = ()
    outcomes: tuple[EntryOutcome, ...] = ()
    #: The landing-order facts, committed after ``writes`` so a link the plan creates stands before its position.
    positions: tuple[PlannedPosition, ...] = ()
    #: The keyed locks the writer declares, in their canonical order, before its first write.
    locks: tuple[LockKey, ...] = ()
    #: The urgencies the writes newly name, checked under ``locks`` before the first write.
    guards: tuple[UrgencyReferenceGuard, ...] = ()


@domain_model
@dataclass(frozen=True)
class ConfigDeclaration:
    secrets: tuple[str, ...] = ()
    declared_forges: tuple[ForgeDeclaration, ...] = ()
    credentials: tuple[CredentialDeclaration, ...] = ()
    work_sources: tuple[WorkSourceDeclaration, ...] = ()
    repositories: tuple[RepositoryDeclaration, ...] = ()
    #: The ``projects`` section, planned by the package that owns projects.
    projects: ApplyPlan = ApplyPlan()
    #: The ``urgencies``, ``urgency_order`` and ``settings`` sections, planned by the package that owns urgencies.
    urgencies: ApplyPlan = ApplyPlan()
    scopes: tuple[RecordDeclaration, ...] = ()
    routines: tuple[RecordDeclaration, ...] = ()
    cadences: tuple[RecordDeclaration, ...] = ()
    #: The urgencies the routine and cadence writes newly name; their locks are declared beside the urgency sections'.
    reference_guards: tuple[UrgencyReferenceGuard, ...] = ()
    reference_locks: tuple[LockKey, ...] = ()
    #: The old secret fields the work-source and repository entries resolve to a credential, in document order.
    old_fields: tuple[DeclaredOldField, ...] = ()


@domain_model
@dataclass(frozen=True)
class StoredConfig:
    """What the edge loaded for the names the document mentions — retired records included."""

    #: Stored work sources and repositories by their current slug.
    work_sources: Mapping[str, ConfiguredWorkSource]
    repositories: Mapping[str, ConfiguredRepository]
    #: The lifecycle state of each listed secret that exists; an absent name is unknown.
    secrets: Mapping[str, RecordState]
    forges: Mapping[str, ConfiguredForge] = field(default_factory=dict[str, ConfiguredForge])
    former_forges: Mapping[str, ConfiguredForge] = field(default_factory=dict[str, ConfiguredForge])
    #: Stored credentials by the current slug of each the document declares, and the one that left each declared slug
    #: none holds.
    credentials: Mapping[str, ConfiguredCredential] = field(default_factory=dict[str, ConfiguredCredential])
    former_credentials: Mapping[str, ConfiguredCredential] = field(default_factory=dict[str, ConfiguredCredential])
    #: Every credential a repository the document declares acts with as the edge read it, by id.
    acting_credentials: Mapping[CredentialId, ConfiguredCredential] = field(
        default_factory=dict[CredentialId, ConfiguredCredential]
    )
    #: For each declared repository slug no repository holds, the repository that left it.
    former_repositories: Mapping[str, ConfiguredRepository] = field(default_factory=dict[str, ConfiguredRepository])
    #: For each declared work-source slug no work source holds, the work source that left it.
    former_work_sources: Mapping[str, ConfiguredWorkSource] = field(default_factory=dict[str, ConfiguredWorkSource])
    #: Stored scopes, routines, and cadences, by their entries' ``key``.
    scopes: Mapping[tuple[str, str], NamedRetirableConfiguredRecord] = field(
        default_factory=dict[tuple[str, str], NamedRetirableConfiguredRecord]
    )
    routines: Mapping[tuple[str, str], NamedRetirableConfiguredRecord] = field(
        default_factory=dict[tuple[str, str], NamedRetirableConfiguredRecord]
    )
    cadences: Mapping[tuple[str, str], NamedRetirableConfiguredRecord] = field(
        default_factory=dict[tuple[str, str], NamedRetirableConfiguredRecord]
    )
    references: DeclaredReferences = DeclaredReferences()


class IConfigApplyWriter(Protocol):
    """Runs every planned write in the caller's unit, which declared the plan's :attr:`ApplyPlan.locks`."""

    def apply(
        self,
        writes: Sequence[PlannedWrite],
        *,
        transaction: LockedTransaction,
        positions: Sequence[PlannedPosition] = (),
        guards: Sequence[UrgencyReferenceGuard] = (),
    ) -> None:
        """Refuse the entry of the first of ``guards`` whose urgency moved, then run each write through the same
        in-transaction checks its per-record verb runs, in order, then append each of ``positions`` while its
        project's landing-order sequence stands at its ``from_seq``. The first refusal raises
        :class:`ApplyEntryRefused`, and the caller's unit rolls back."""
        ...


def _write_locks(writes: Sequence[PlannedWrite]) -> set[LockKey]:
    """The keys this section's ``writes`` rely on: each forge a forge write writes, each credential a credential write
    writes with the forge and secret it names, and each forge, secret and credential a work-source or repository write
    names."""
    keys: set[LockKey] = set()
    for write in writes:
        record = write.record
        if isinstance(record, ConfiguredForge):
            keys.add(forge_lock(record.forge_id))
        elif isinstance(record, ConfiguredCredential):
            keys.update([*record.locks(), credential_lock(record.credential_id)])
        elif isinstance(record, ConfiguredWorkSource | ConfiguredRepository):
            keys.update(record.locks())
    return keys


def reconcile(declaration: ConfigDeclaration, stored: StoredConfig, ctx: ChangeContext, *, at: datetime) -> ApplyPlan:
    """The ordered writes and outcome rows that bring the stored records to the declaration.
    Raises :class:`ApplyEntryRefused` at the first entry the declaration cannot be applied for."""
    for index, name in enumerate(declaration.secrets):
        state = stored.secrets.get(name)
        if state is not RecordState.ACTIVE:
            raise ApplyEntryRefused(SECRETS_SECTION, index, SecretNotActive(name, retired=state is not None))
    plan = _Accumulator()
    _reconcile_section(_ForgeSection(declaration.declared_forges, stored, ctx, at), stored.forges, plan)
    _reconcile_section(_CredentialSection(declaration.credentials, stored, ctx, at), stored.credentials, plan)
    _reconcile_section(_WorkSourceSection(declaration.work_sources, stored, ctx, at), stored.work_sources, plan)
    _reconcile_section(_RepositorySection(declaration.repositories, stored, ctx, at), stored.repositories, plan)
    plan.writes.extend(declaration.projects.writes)
    plan.outcomes.extend(declaration.projects.outcomes)
    plan.writes.extend(declaration.urgencies.writes)
    plan.outcomes.extend(declaration.urgencies.outcomes)
    # Scopes reconcile first, so a routine may name a scope the same document declares, and cadences last, so a
    # document may declare a routine and the cadence that keeps it.
    for section, kind, declared, stored_records in (
        (SCOPES_SECTION, RecordKind.SCOPE, declaration.scopes, stored.scopes),
        (ROUTINES_SECTION, RecordKind.ROUTINE, declaration.routines, stored.routines),
        (CADENCES_SECTION, RecordKind.CADENCE, declaration.cadences, stored.cadences),
    ):
        _reconcile_section(_DeclaredRecordSection(section, kind, declared, stored, ctx, at), stored_records, plan)
    return ApplyPlan(
        writes=tuple(plan.writes),
        outcomes=tuple(plan.outcomes),
        positions=declaration.projects.positions,
        locks=tuple(
            sorted(
                {
                    *declaration.projects.locks,
                    *declaration.urgencies.locks,
                    *declaration.reference_locks,
                    *(key for old in declaration.old_fields for key in old.locks()),
                    *_write_locks(plan.writes),
                }
            )
        ),
        guards=declaration.reference_guards,
    )


@domain_model
@dataclass
class _Accumulator:
    """The writes and outcome rows a reconcile has planned so far, in order."""

    writes: list[PlannedWrite] = field(default_factory=list[PlannedWrite])
    outcomes: list[EntryOutcome] = field(default_factory=list[EntryOutcome])


class _Section[K: Hashable, D, R: ConfiguredRecord](Protocol):
    """One kind's part of the reconcile loop: the entries the document declares for it and the verbs that decide
    each. Every verb returns the record to write with its change, or ``None`` when it changes nothing."""

    section: str
    kind: RecordKind
    #: The document field a repeated entry is reported against.
    handle_field: str

    @property
    def declared(self) -> Sequence[D]: ...

    def key(self, entry: D) -> K: ...

    def label(self, entry: D) -> str:
        """What names the entry in a refusal and in a no-change outcome row."""
        ...

    def handle(self, record: R) -> str:
        """What names the record in its outcome row."""
        ...

    def guard(self, entry: D, record: R | None) -> None:
        """:class:`ConfigFieldError` when the entry cannot be applied to ``record`` (``None`` when it creates)."""
        ...

    def create(self, entry: D) -> tuple[R, ConfigChange]: ...

    def enable(self, record: R) -> tuple[R, ConfigChange] | None:
        """Re-enable a retired ``record``; ``None`` when it is not retired."""
        ...

    def edit(self, entry: D, record: R) -> tuple[R, ConfigChange] | None: ...

    def settle(self, entry: D, record: R) -> tuple[R, ConfigChange] | None:
        """Any write that settles ``record`` after its create or edit."""
        ...


class _SlugEntry(Protocol):
    @property
    def slug(self) -> str: ...


class _SlugSection[D: _SlugEntry, R: SluggedRetirableConfiguredRecord]:
    """What a kind keyed by slug and declared by this package shares: the entry's slug is its key, its label and
    its record's handle, a retired record is re-enabled, and nothing settles after a create or edit."""

    handle_field = "slug"

    def __init__(self, declared: Sequence[D], stored: StoredConfig, ctx: ChangeContext, at: datetime) -> None:
        self.declared = declared
        self._stored = stored
        self._ctx = ctx
        self._at = at

    def key(self, entry: D) -> str:
        return entry.slug

    def label(self, entry: D) -> str:
        return entry.slug

    def handle(self, record: R) -> str:
        return record.slug

    def enable(self, record: R) -> tuple[R, ConfigChange] | None:
        return record.set_retired(False, self._ctx, if_match=None, at=self._at) if record.retired else None

    def settle(self, entry: D, record: R) -> tuple[R, ConfigChange] | None:
        return None


class _ForgeSection(_SlugSection[ForgeDeclaration, ConfiguredForge]):
    section = FORGES_SECTION
    kind = RecordKind.FORGE

    def guard(self, entry: ForgeDeclaration, record: ConfiguredForge | None) -> None:
        require_declarable_forge(entry.slug, entry.kind, record, self._stored.former_forges.get(entry.slug))

    def create(self, entry: ForgeDeclaration) -> tuple[ConfiguredForge, ConfigChange]:
        return ConfiguredForge.new(
            entry.slug, entry.name, entry.kind, entry.fields, self._ctx, at=self._at, forge_id=entry.forge_id
        )

    def edit(self, entry: ForgeDeclaration, record: ConfiguredForge) -> tuple[ConfiguredForge, ConfigChange] | None:
        return record.edit(entry.edit, self._ctx, if_match=None, at=self._at)


class _CredentialSection(_SlugSection[CredentialDeclaration, ConfiguredCredential]):
    section = CREDENTIALS_SECTION
    kind = RecordKind.CREDENTIAL

    def guard(self, entry: CredentialDeclaration, record: ConfiguredCredential | None) -> None:
        draft = entry.draft
        left = self._stored.former_credentials.get(entry.slug)
        require_declarable_credential(draft.slug, draft.forge_id, draft.binding, record, left)

    def create(self, entry: CredentialDeclaration) -> tuple[ConfiguredCredential, ConfigChange]:
        binding = binding_named(entry.draft.binding)
        return ConfiguredCredential.new(entry.draft, binding, self._ctx, at=self._at, credential_id=entry.credential_id)

    def edit(
        self, entry: CredentialDeclaration, record: ConfiguredCredential
    ) -> tuple[ConfiguredCredential, ConfigChange] | None:
        binding = binding_named(record.fields.binding)
        return record.edit(entry.edit, binding, self._ctx, if_match=None, at=self._at)


class _WorkSourceSection(_SlugSection[WorkSourceDeclaration, ConfiguredWorkSource]):
    section = WORK_SOURCES_SECTION
    kind = RecordKind.WORK_SOURCE

    def guard(self, entry: WorkSourceDeclaration, record: ConfiguredWorkSource | None) -> None:
        _require_unclaimed("work source", entry.slug, record, self._stored.former_work_sources.get(entry.slug))

    def create(self, entry: WorkSourceDeclaration) -> tuple[ConfiguredWorkSource, ConfigChange]:
        return ConfiguredWorkSource.new(
            entry.slug, entry.name, entry.fields, self._ctx, at=self._at, work_source_id=entry.work_source_id
        )

    def edit(
        self, entry: WorkSourceDeclaration, record: ConfiguredWorkSource
    ) -> tuple[ConfiguredWorkSource, ConfigChange] | None:
        return record.edit(entry.edit, self._ctx, if_match=None, at=self._at)


class _RepositorySection(_SlugSection[RepositoryDeclaration, ConfiguredRepository]):
    section = REPOSITORIES_SECTION
    kind = RecordKind.REPOSITORY

    def guard(self, entry: RepositoryDeclaration, record: ConfiguredRepository | None) -> None:
        _require_unclaimed("repository", entry.slug, record, self._stored.former_repositories.get(entry.slug))

    def create(self, entry: RepositoryDeclaration) -> tuple[ConfiguredRepository, ConfigChange]:
        return ConfiguredRepository.new(
            entry.slug, entry.name, entry.fields, self._ctx, at=self._at, repository_id=entry.repository_id
        )

    def edit(
        self, entry: RepositoryDeclaration, record: ConfiguredRepository
    ) -> tuple[ConfiguredRepository, ConfigChange] | None:
        return record.edit(entry.edit, self._ctx, if_match=None, at=self._at)


class _DeclaredRecordSection:
    """A kind owned outside this package — the garden's scopes and routines, and the cadences — whose entries
    bring their own reference checks, create and settle."""

    handle_field = "name"

    def __init__(
        self,
        section: str,
        kind: RecordKind,
        declared: Sequence[RecordDeclaration],
        stored: StoredConfig,
        ctx: ChangeContext,
        at: datetime,
    ) -> None:
        self.section = section
        self.kind = kind
        self.declared = declared
        self._stored = stored
        self._ctx = ctx
        self._at = at

    def key(self, entry: RecordDeclaration) -> tuple[str, str]:
        return entry.key

    def label(self, entry: RecordDeclaration) -> str:
        return entry.handle

    def handle(self, record: NamedRetirableConfiguredRecord) -> str:
        return record.handle

    def guard(self, entry: RecordDeclaration, record: NamedRetirableConfiguredRecord | None) -> None:
        entry.check(self._stored.references, record)

    def create(self, entry: RecordDeclaration) -> tuple[NamedRetirableConfiguredRecord, ConfigChange]:
        return entry.create(self._ctx, at=self._at)

    def enable(
        self, record: NamedRetirableConfiguredRecord
    ) -> tuple[NamedRetirableConfiguredRecord, ConfigChange] | None:
        return record.set_retired(False, self._ctx, if_match=None, at=self._at) if record.retired else None

    def edit(
        self, entry: RecordDeclaration, record: NamedRetirableConfiguredRecord
    ) -> tuple[NamedRetirableConfiguredRecord, ConfigChange] | None:
        return entry.edit_record(record, self._ctx, at=self._at)

    def settle(
        self, entry: RecordDeclaration, record: NamedRetirableConfiguredRecord
    ) -> tuple[NamedRetirableConfiguredRecord, ConfigChange] | None:
        return entry.settle(record, self._stored.references, self._ctx, at=self._at)


def _reconcile_section[K: Hashable, D, R: ConfiguredRecord](
    kind: _Section[K, D, R], stored: Mapping[K, R], plan: _Accumulator
) -> None:
    seen: set[K] = set()
    for index, entry in enumerate(kind.declared):
        try:
            key = kind.key(entry)
            if key in seen:
                raise ConfigFieldError(kind.handle_field, f"{kind.label(entry)!r} is named twice in this document")
            seen.add(key)
            record = stored.get(key)
            kind.guard(entry, record)
            if record is None:
                record, change = kind.create(entry)
                _write(kind, index, record, None, change, plan)
                _settle(kind, index, entry, record, plan)
                continue
            written = False
            enabled = kind.enable(record)
            if enabled is not None:
                record, change = enabled
                _write(kind, index, record, change.revision - 1, change, plan)
                written = True
            edited = kind.edit(entry, record)
            if edited is not None:
                after, change = edited
                _write(kind, index, after, record.revision, change, plan)
                record = after
                written = True
            written = _settle(kind, index, entry, record, plan) or written
            if not written:
                plan.outcomes.append(EntryOutcome(kind.kind, kind.label(entry), None))
        except (ConfigFieldError, BuiltInWorkSource) as exc:
            raise ApplyEntryRefused(kind.section, index, exc) from exc


def _require_unclaimed(
    kind: str,
    slug: str,
    record: ConfiguredRepository | ConfiguredWorkSource | ConfiguredForge | None,
    left: ConfiguredRepository | ConfiguredWorkSource | ConfiguredForge | None,
) -> None:
    """:class:`ConfigFieldError` when an entry names a ``slug`` no record of its ``kind`` holds but ``left`` left:
    name that record by its current slug, or choose another."""
    if record is None and left is not None:
        left_id = (
            left.repository_id
            if isinstance(left, ConfiguredRepository)
            else left.work_source_id
            if isinstance(left, ConfiguredWorkSource)
            else left.forge_id
        )
        raise ConfigFieldError(
            "slug",
            f"{slug!r} is a slug {kind} {left.slug!r} ({left_id}) left; "
            f"name that {kind} by its current slug, or choose another",
        )


def require_declarable_forge(
    slug: str, kind: str, record: ConfiguredForge | None, left: ConfiguredForge | None
) -> None:
    """The refusals a declared forge entry meets before any write: a slug another forge left, and a changed kind."""
    _require_unclaimed("forge", slug, record, left)
    if record is not None and kind != record.kind:
        raise ForgeKindImmutable("kind", f"forge {slug} is a {record.kind} forge; kind is immutable")


@domain_model
@dataclass(frozen=True)
class DeclaredForgeFacts:
    """What the forge apply decision reads of one document entry: its slug and kind, its create fields, and the
    sparse edit of only the fields it states."""

    slug: str
    kind: str
    fields: ForgeFields
    edit: ForgeEdit


def require_appliable_forges(
    entries: Sequence[DeclaredForgeFacts],
    held: Mapping[str, ConfiguredForge],
    former: Mapping[str, ConfiguredForge],
) -> None:
    """:class:`ApplyEntryRefused` in the ``forges`` section at the first entry that cannot be applied: a slug named
    twice, an entry :func:`require_declarable_forge` refuses, or an API origin two forges would hold once the
    document applies — a stored forge's fields merged with its entry's sparse edit, a new entry's own fields."""
    projected = {slug: forge.fields for slug, forge in held.items()}
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        try:
            if entry.slug in seen:
                raise ConfigFieldError("slug", f"{entry.slug!r} is named twice in this document")
            seen.add(entry.slug)
            stored = held.get(entry.slug)
            require_declarable_forge(entry.slug, entry.kind, stored, former.get(entry.slug))
            projected[entry.slug] = (
                canonical_fields(entry.fields) if stored is None else merge(stored.fields, entry.edit)
            )
        except ConfigFieldError as exc:
            raise ApplyEntryRefused(FORGES_SECTION, index, exc) from exc
    origins: dict[str, str] = {}
    for slug, fields in projected.items():
        if (holder := origins.get(fields.api_base)) is not None and holder != slug:
            index = next((i for i, e in enumerate(entries) if e.slug == slug), 0)
            raise ApplyEntryRefused(
                FORGES_SECTION, index, ConfigFieldError("api_base", f"origin is held by forge {holder}")
            )
        origins[fields.api_base] = slug


def _settle[K: Hashable, D, R: ConfiguredRecord](
    kind: _Section[K, D, R], index: int, entry: D, record: R, plan: _Accumulator
) -> bool:
    """Plan the write that settles a record after its create or edit; ``False`` when it needs none."""
    decided = kind.settle(entry, record)
    if decided is None:
        return False
    settled, change = decided
    _write(kind, index, settled, change.revision - 1, change, plan)
    return True


def _write[K: Hashable, D, R: ConfiguredRecord](
    kind: _Section[K, D, R], index: int, record: R, from_revision: int | None, change: ConfigChange, plan: _Accumulator
) -> None:
    plan.writes.append(PlannedWrite(kind.section, index, record, from_revision, change))
    plan.outcomes.append(EntryOutcome(kind.kind, kind.handle(record), change.op, change.diff))
