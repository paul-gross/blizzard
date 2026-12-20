"""Work-source records: the stored shape, validation, sparse merge, and the seams.

A work source has the configured-record shape (``bzh:configured-record``) and its three names
(``bzh:configured-record-names``). ``hub`` is never a work source's slug, current or former: the built-in source holds
that key."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import NewType, Protocol

from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config import lifecycle
from winter_fleet.hub.domain.config.changes import (
    RETIRED_FIELD,
    ChangeContext,
    ChangeOp,
    ConfigChange,
    FieldChange,
    RecordKind,
)
from winter_fleet.hub.domain.config.credential_naming import CredentialId, credential_lock, require_link_kept
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import ForgeId, forge_lock
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.id_or_slug import IIdOrSlugLookup, SluggedKind
from winter_fleet.hub.domain.kernel.id_or_slug import resolve as resolve_reference
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.slugs import NAME_MAX, SLUG_MAX, DisplayName, Slug
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, Transaction
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType

WorkSourceId = NewType("WorkSourceId", str)

# The only work-source provider grammar a source may declare; an unknown provider fails
# at config load, not at first use.
KNOWN_WORK_SOURCE_PROVIDERS = {"github"}

#: The credential bindings each provider can act with; a provider absent here acts with none.
PROVIDER_BINDINGS: Mapping[str, frozenset[str]] = {"github": frozenset({"github.token", "github.app-installation"})}

#: How long a successful read of a source's work item answers for it, in seconds, where the source sets no hold.
DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS = 300
#: How long one request a source sends may take, in seconds, where the source sets no timeout.
DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS = 30.0

_GITHUB_LOCATOR = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

#: The mutable fields, in the order a diff lists them.
_FIELDS = ("provider", "locator", "forge_id", "annotate", "held_for_seconds", "timeout_seconds")
#: Every field a diff lists, by wire name: the record's own handle and label, then the mutable fields — the forge
#: recorded by its id under ``forge``, as every reference is held.
#: The credential is recorded by its id under ``credential``.
_DIFF_FIELDS = (
    "slug",
    "name",
    "provider",
    "locator",
    "forge",
    "annotate",
    "credential",
    "held_for_seconds",
    "timeout_seconds",
)
#: The field a change listed under a wire name reads, where it differs from the wire name.
_DIFF_NAMES = {"forge": "forge_id", "credential": "credential_id"}


class WorkSourceSlugTaken(Exception):
    def __init__(self, slug: str) -> None:
        super().__init__(f"work source {slug} already exists")
        self.slug = slug


class WorkSourceLocatorTaken(Exception):
    """``(provider, locator)`` already belongs to ``holder`` — retired holders keep their claim."""

    def __init__(self, provider: str, locator: str, *, holder: str) -> None:
        super().__init__(f"{provider} locator {locator} already belongs to work source {holder}; enable it instead")
        self.holder = holder


class BuiltInWorkSource(Exception):
    """The built-in ``hub`` source is never written."""

    def __init__(self) -> None:
        super().__init__(f"work source {RESERVED_HUB_SOURCE_NAME} is built in and cannot be changed")


@domain_model
@dataclass(frozen=True)
class WorkSourceSlug(Slug):
    """A work source's slug, in the shared slug grammar; ``hub`` is the built-in source's and never one."""

    @classmethod
    def parse(cls, raw: str) -> WorkSourceSlug:
        """:class:`ConfigFieldError` on ``slug`` when ``raw`` is outside the slug alphabet or length, or is ``hub``."""
        slug = cls.of(raw)
        if slug is None:
            raise ConfigFieldError(
                "slug",
                f"must be 1-{SLUG_MAX} lowercase letters, digits and single inner hyphens, got {raw!r}",
            )
        if is_built_in(slug.value):
            raise ConfigFieldError("slug", f"{raw!r} is reserved for the built-in hub source")
        return slug


@domain_model
@dataclass(frozen=True)
class WorkSourceName(DisplayName):
    """A work source's display name, in the shared display-name grammar."""

    @classmethod
    def parse(cls, raw: str) -> WorkSourceName:
        """:class:`ConfigFieldError` on ``name`` when ``raw`` is blank, too long, or padded."""
        name = cls.of(raw)
        if name is None:
            raise ConfigFieldError(
                "name", f"must be 1-{NAME_MAX} characters with no leading or trailing whitespace, got {raw!r}"
            )
        return name


def _work_source_slug(raw: str) -> WorkSourceSlug | None:
    """The slug ``raw`` spells, or ``None`` — ``hub`` among them, which resolves to no configured source."""
    slug = WorkSourceSlug.of(raw)
    return None if slug is None or is_built_in(slug.value) else slug


#: Work sources as the shared id-or-slug resolution sees them.
WORK_SOURCE_KIND = SluggedKind(IdPrefix.WORK_SOURCE, WorkSourceId, _work_source_slug)

#: The reads a resolution needs; :class:`IReadWorkSourceRepository` is one.
type IWorkSourceLookup = IIdOrSlugLookup[WorkSourceId, WorkSourceSlug, ConfiguredWorkSource]


@domain_model
@dataclass(frozen=True)
class WorkSourceFields:
    """The mutable fields of a work source: its provider and locator, the forge whose tracker it reads, by id — of the
    provider's kind — and the credential it acts with. ``held_for_seconds`` and ``timeout_seconds`` of ``None`` are
    unset, each reading its default: :data:`DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS` and
    :data:`DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS`. A hold of ``0`` holds nothing."""

    provider: str
    locator: str
    forge_id: ForgeId
    annotate: bool
    credential_id: CredentialId = field(kw_only=True)
    held_for_seconds: int | None = field(default=None, kw_only=True)
    timeout_seconds: float | None = field(default=None, kw_only=True)

    @property
    def held_for(self) -> timedelta:
        """How long a successful read answers for its item — the default where unset."""
        return held_for_in_force(self.held_for_seconds)

    @property
    def timeout(self) -> float:
        """How long one request may take, in seconds — the default where unset."""
        return timeout_in_force(self.timeout_seconds)


def held_for_in_force(held_for_seconds: int | None) -> timedelta:
    """The hold a source stating ``held_for_seconds`` reads under; an unset one is the default."""
    return timedelta(seconds=DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS if held_for_seconds is None else held_for_seconds)


def timeout_in_force(timeout_seconds: float | None) -> float:
    """The per-request timeout, in seconds, a source stating ``timeout_seconds`` reads under; unset is the default."""
    return DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds


@domain_model
@dataclass(frozen=True)
class WorkSourceDraft:
    """A work source's fields before its forge and credential are resolved — every field but those two."""

    provider: str
    locator: str
    annotate: bool
    held_for_seconds: int | None = None
    timeout_seconds: float | None = None

    def on(self, forge_id: ForgeId, *, credential_id: CredentialId) -> WorkSourceFields:
        """The fields of a work source reading its tracker on the forge ``forge_id``, acting with ``credential_id``."""
        return WorkSourceFields(
            self.provider,
            self.locator,
            forge_id,
            self.annotate,
            credential_id=credential_id,
            held_for_seconds=self.held_for_seconds,
            timeout_seconds=self.timeout_seconds,
        )


@domain_model
@dataclass(frozen=True)
class ConfiguredWorkSource:
    """A stored work source. ``retired`` derives from the newest lifecycle fact. Nothing references a work source by
    its ``slug`` or ``name``; a work source's change rows are keyed by its id.

    Each verb returns the record to write with the :class:`ConfigChange` committed beside it,
    or ``None`` when the verb changes nothing and so writes nothing."""

    work_source_id: WorkSourceId
    slug: str
    name: str
    fields: WorkSourceFields
    revision: int
    created_at: datetime
    created_by: str
    retired: bool = False

    def locks(self) -> list[LockKey]:
        """The keyed locks a write of the work source relies on: the forge's and the credential's it names."""
        return [forge_lock(self.fields.forge_id), credential_lock(self.fields.credential_id)]

    @classmethod
    def new(
        cls,
        slug: str,
        name: str | None,
        fields: WorkSourceFields,
        ctx: ChangeContext,
        *,
        at: datetime,
        work_source_id: WorkSourceId | None = None,
    ) -> tuple[ConfiguredWorkSource, ConfigChange]:
        """A new record at revision 1; a ``name`` of ``None`` is the slug. ``work_source_id`` is minted when not given —
        a document apply mints the id of a record it creates before it plans the links to it."""
        parsed = WorkSourceSlug.parse(slug)
        label = parsed.value if name is None else WorkSourceName.parse(name).value
        validate_fields(fields)
        record = cls(
            work_source_id=work_source_id or WorkSourceId(Id.mint_at(IdPrefix.WORK_SOURCE, at).value),
            slug=parsed.value,
            name=label,
            fields=fields,
            revision=1,
            created_at=at,
            created_by=ctx.actor,
        )
        return record, record._change(ctx, ChangeOp.CREATE, diff(None, record), at)

    def require_revision(self, if_match: int | None) -> None:
        """:class:`ConfigRevisionConflict` when ``if_match`` names a revision other than the stored one."""
        lifecycle.require_revision(if_match, self.revision, kind="work source", key=self.work_source_id)

    def edit(
        self, edit: WorkSourceEdit, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[ConfiguredWorkSource, ConfigChange] | None:
        """Apply a sparse edit, legal from either state. The revision check comes first, even for an edit that changes
        nothing; an empty diff never re-validates the stored fields. An edit naming no credential may not move the
        record's forge (:func:`~winter_fleet.hub.domain.config.credential_naming.require_link_kept`)."""
        self.require_revision(if_match)
        slug, name = merge_labels(self, edit)
        fields = merge(self.fields, edit)
        require_link_kept(self.fields.credential_id, edit.credential_id, (self.fields.forge_id, fields.forge_id))
        edited = replace(self, slug=slug, name=name, fields=fields)
        changes = diff(self, edited)
        if not changes:
            return None
        validate_fields(edited.fields)
        edited = replace(edited, revision=self.revision + 1)
        return edited, edited._change(ctx, ChangeOp.EDIT, changes, at)

    def ref(self) -> WorkSourceRef:
        return WorkSourceRef(self.work_source_id, self.slug)

    def slug_left_for(self, edited: ConfiguredWorkSource) -> str | None:
        """The slug this record leaves when ``edited`` replaces it — ``None`` when the slug stays."""
        return lifecycle.slug_left_for(self.slug, edited.slug)

    def set_retired(
        self, retired: bool, ctx: ChangeContext, *, if_match: int | None, at: datetime
    ) -> tuple[ConfiguredWorkSource, ConfigChange] | None:
        """Retire or enable; ``None`` when the record already stands there (a redundant verb writes nothing)."""
        self.require_revision(if_match)
        op = lifecycle.transition(self.retired, retired)
        if op is None:
            return None
        moved = replace(self, revision=self.revision + 1, retired=retired)
        flip = lifecycle.field_changes(((RETIRED_FIELD, self.retired, retired),))
        return moved, moved._change(ctx, op, flip, at)

    def _change(self, ctx: ChangeContext, op: ChangeOp, changes: tuple[FieldChange, ...], at: datetime) -> ConfigChange:
        return ConfigChange.of(ctx, RecordKind.WORK_SOURCE, self.work_source_id, self.revision, op, changes, at)


@domain_model
@dataclass(frozen=True)
class WorkSourceRef:
    """A work source as a reference resolves it: its id, and the slug it currently answers to."""

    work_source_id: WorkSourceId
    slug: str


@domain_model
@dataclass(frozen=True)
class WorkSourceEdit:
    """A sparse edit: :data:`UNSET` leaves a field; ``None`` clears ``held_for_seconds`` or ``timeout_seconds`` back to
    its default and is refused naming any other field — on ``credential_id`` too, so a write never unlinks a record
    from its credential."""

    slug: str | None | UnsetType = UNSET
    name: str | None | UnsetType = UNSET
    provider: str | UnsetType = UNSET
    locator: str | UnsetType = UNSET
    forge_id: ForgeId | UnsetType = UNSET
    annotate: bool | UnsetType = UNSET
    credential_id: CredentialId | None | UnsetType = UNSET
    held_for_seconds: int | None | UnsetType = UNSET
    timeout_seconds: float | None | UnsetType = UNSET


def is_built_in(key: str) -> bool:
    """Whether ``key`` is the built-in hub source's, which no configured record may claim or change."""
    return key == RESERVED_HUB_SOURCE_NAME


def require_configurable(key: str) -> None:
    """:class:`BuiltInWorkSource` when ``key`` is the built-in hub source's."""
    if is_built_in(key):
        raise BuiltInWorkSource()


def require_known_provider(provider: str) -> None:
    """:class:`ConfigFieldError` on ``provider`` when no work-source provider grammar is ``provider`` — checked before
    the forge a write names, whose kind the provider decides."""
    if provider not in KNOWN_WORK_SOURCE_PROVIDERS:
        known = sorted(KNOWN_WORK_SOURCE_PROVIDERS)
        raise ConfigFieldError("provider", f"unknown provider {provider!r} (known: {known})")


def validate_fields(fields: WorkSourceFields) -> None:
    require_known_provider(fields.provider)
    if not fields.forge_id or not fields.forge_id.strip():
        raise ConfigFieldError("forge", "must not be blank")
    if fields.provider == "github" and not _GITHUB_LOCATOR.match(fields.locator):
        raise ConfigFieldError("locator", f"github locator must be owner/name, got {fields.locator!r}")
    if fields.held_for_seconds is not None and fields.held_for_seconds < 0:
        raise ConfigFieldError("held_for_seconds", f"must be at least 0, got {fields.held_for_seconds}")
    if fields.timeout_seconds is not None and not 0 < fields.timeout_seconds < math.inf:
        raise ConfigFieldError(
            "timeout_seconds", f"must be a finite number greater than 0, got {fields.timeout_seconds}"
        )


def merge(current: WorkSourceFields, edit: WorkSourceEdit) -> WorkSourceFields:
    """``current`` with every set field of ``edit`` applied; ``None`` is refused naming the field."""
    return replace(
        current,
        provider=_merged_required("provider", current.provider, edit.provider),
        locator=_merged_required("locator", current.locator, edit.locator),
        forge_id=_merged_required("forge_id", current.forge_id, edit.forge_id),
        annotate=_merged_required("annotate", current.annotate, edit.annotate),
        credential_id=_merged_required("credential", current.credential_id, edit.credential_id),
        held_for_seconds=_merged_optional(current.held_for_seconds, edit.held_for_seconds),
        timeout_seconds=_merged_optional(current.timeout_seconds, edit.timeout_seconds),
    )


def _merged_optional[T](current: T | None, value: T | None | UnsetType) -> T | None:
    return current if isinstance(value, UnsetType) else value


def _merged_required[T](name: str, current: T, value: T | None | UnsetType) -> T:
    if value is UNSET:
        return current
    if value is None:
        raise ConfigFieldError(name, "must not be null")
    return value


def merge_labels(current: ConfiguredWorkSource, edit: WorkSourceEdit) -> tuple[str, str]:
    """The slug and name ``current`` holds once ``edit`` applies; a set one is validated whether or not it differs,
    and ``None`` is refused naming the field."""
    return lifecycle.merge_labels(
        current.slug,
        current.name,
        edit.slug,
        edit.name,
        parse_slug=WorkSourceSlug.parse,
        parse_name=WorkSourceName.parse,
    )


def diff(old: ConfiguredWorkSource | None, new: ConfiguredWorkSource) -> tuple[FieldChange, ...]:
    """The fields that differ, by wire name. With no ``old`` (a create), every set field
    is listed against ``None``."""
    return lifecycle.field_changes(
        (name, None if old is None else _field(old, name), _field(new, name)) for name in _DIFF_FIELDS
    )


def _field(record: ConfiguredWorkSource, name: str) -> object:
    return getattr(record if name in ("slug", "name") else record.fields, _DIFF_NAMES.get(name, name))


class IReadWorkSourceRepository(Protocol):
    """Read-only work-source operations."""

    def get(self, work_source_id: WorkSourceId) -> ConfiguredWorkSource | None: ...

    def get_many(self, work_source_ids: list[WorkSourceId]) -> dict[WorkSourceId, ConfiguredWorkSource]:
        """Every named source that exists, keyed by id (``bzh:bulk-reconstitution``)."""
        ...

    def list_all(self, *, include_retired: bool) -> list[ConfiguredWorkSource]:
        """Ordered by slug; retired sources only when ``include_retired``."""
        ...

    def get_by_slug(self, slug: WorkSourceSlug) -> ConfiguredWorkSource | None:
        """The work source whose current slug is ``slug``."""
        ...

    def get_by_former_slug(self, slug: WorkSourceSlug) -> ConfiguredWorkSource | None:
        """The work source that left ``slug``, while no work source holds it again."""
        ...

    def resolve(self, value: str) -> ConfiguredWorkSource | None:
        """The work source an id or slug names (:func:`resolve_work_source_reference`)."""
        ...

    def naming_credential(
        self, credential_id: CredentialId, *, transaction: Transaction | None = None
    ) -> list[ConfiguredWorkSource]:
        """Every work source acting with ``credential_id``, retired ones included, ordered by slug — read in
        ``transaction`` when one is given."""
        ...


def resolve_work_source_reference(value: str, sources: IWorkSourceLookup) -> ConfiguredWorkSource | None:
    """The work source ``value`` names — an id, a current slug, or a slug it left — or ``None``. ``hub`` names none."""
    return resolve_reference(value, WORK_SOURCE_KIND, sources)


class IWriteWorkSourceRepository(IReadWorkSourceRepository, Protocol):
    """Adds the work-source writes; each method commits ``change`` in the same transaction as
    the record write."""

    def create(
        self, record: ConfiguredWorkSource, *, change: ConfigChange, transaction: LockedTransaction
    ) -> ConfiguredWorkSource:
        """Insert in ``transaction``, which locks the forge and credential ``record`` names, taking ``record.slug``
        from any work source that left it. :class:`WorkSourceSlugTaken` / :class:`WorkSourceLocatorTaken` on a
        collision."""
        ...

    def update(
        self,
        record: ConfiguredWorkSource,
        *,
        from_revision: int,
        left_slug: str | None,
        change: ConfigChange,
        transaction: LockedTransaction,
    ) -> ConfiguredWorkSource:
        """In ``transaction``, which locks the forge and credential ``record`` names, compare-and-set ``from_revision``,
        writing ``record``'s fields and revision; :class:`ConfigRevisionConflict` when the stored revision has moved.
        When ``left_slug`` is set the slug moves in the same transaction: the former-slug row holding the new slug is
        removed and ``left_slug`` becomes this work source's former slug at ``change.recorded_at``.
        :class:`WorkSourceSlugTaken` when another work source holds the new slug as its current one."""
        ...

    def record_lifecycle(
        self,
        record: ConfiguredWorkSource,
        *,
        retired: bool,
        from_revision: int,
        at: datetime,
        by: str,
        change: ConfigChange,
        transaction: LockedTransaction,
    ) -> ConfiguredWorkSource:
        """In ``transaction``, which locks the forge and credential ``record`` names, append the lifecycle fact and move
        the revision to ``record.revision``, as one compare-and-set on ``from_revision``."""
        ...
