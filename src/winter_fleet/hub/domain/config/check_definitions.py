"""Named commands and their local, independently revisioned owners."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from winter_fleet.foundation.check_definitions import CheckField, CheckPolicy, CheckScope, valid_check_slug
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, ConfigChange, FieldChange, RecordKind
from winter_fleet.hub.domain.config.forges import ForgeId
from winter_fleet.hub.domain.config.repositories import RepositoryId
from winter_fleet.hub.domain.kernel.locks import LockKey, LockNamespace
from winter_fleet.hub.domain.kernel.transactions import (
    IHubTransactions,
    LockedTransaction,
    ReadTransaction,
    Transaction,
)


class CheckConfigurationError(Exception):
    """The requested project or its stored definitions could not be read."""


class CheckNotFound(CheckConfigurationError):
    """No active owner or no such local definition."""


class InvalidCheck(Exception):
    field: CheckField

    def __init__(self, field: CheckField) -> None:
        self.field = field
        super().__init__(f"Invalid check {field}")


class CheckExists(Exception):
    """There is already a local definition with this slug."""


class StaleChecks(Exception):
    def __init__(self, revision: int) -> None:
        self.revision = revision
        super().__init__("The check collection has changed")


def validate_slug(slug: object) -> None:
    if not valid_check_slug(slug):
        raise InvalidCheck("slug")


@domain_model
@dataclass(frozen=True)
class Definition:
    slug: str
    command: str = field(repr=False)
    policy: CheckPolicy = "always"

    def __post_init__(self) -> None:
        validate_slug(self.slug)
        if not self.command.strip() or "\0" in self.command:
            raise InvalidCheck("command")
        if self.policy not in ("always", "changed"):
            raise InvalidCheck("policy")


@domain_model
@dataclass(frozen=True, kw_only=True)
class Effective(Definition):
    source: CheckScope
    overrides: bool


@domain_model
@dataclass(frozen=True)
class Collection:
    revision: int
    local: tuple[Definition, ...]
    effective: tuple[Effective, ...]


def collection(
    scope: CheckScope, revision: int, local: tuple[Definition, ...], base: tuple[Definition, ...] = ()
) -> Collection:
    """Resolve whole definitions. An inherited command is never a local edit target."""
    if scope == "workspace" and any(row.policy != "always" for row in local):
        raise InvalidCheck("policy")
    inherited = {row.slug: row for row in base}
    winners = inherited | {row.slug: row for row in local}
    own = {row.slug for row in local}
    effective = tuple(
        Effective(
            row.slug,
            row.command,
            row.policy,
            source=scope if slug in own else "repository",
            overrides=slug in inherited and slug in own,
        )
        for slug, row in sorted(winners.items())
    )
    return Collection(revision, local, effective)


@domain_model
@dataclass(frozen=True)
class RepositoryChecks:
    repository_id: RepositoryId
    repository_slug: str
    repository_name: str
    forge_id: ForgeId
    owner: str
    repo: str
    base_branch: str
    inherited: bool
    checks: tuple[Effective, ...]
    history: str = "any"


@domain_model
@dataclass(frozen=True)
class ProjectChecks:
    workspace: tuple[Effective, ...]
    repositories: tuple[RepositoryChecks, ...]


@domain_model
@dataclass(frozen=True)
class CheckOwner:
    project_id: str | None = None
    repository_id: str | None = None

    def scope(self) -> CheckScope:
        if self.repository_id is None:
            return "workspace"
        return "repository" if self.project_id is None else "link"

    def history_key(self) -> tuple[RecordKind, str]:
        if self.repository_id is not None:
            kind = RecordKind.REPOSITORY_CHECKS if self.project_id is None else RecordKind.LINK_CHECKS
            return kind, self.repository_id
        if self.project_id is None:
            raise CheckNotFound
        return RecordKind.WORKSPACE_CHECKS, self.project_id


def checks_owner_lock(owner: CheckOwner) -> LockKey:
    # Length prefixes distinguish every pair, including missing and empty ids.
    parts = (owner.project_id, owner.repository_id)
    key = "".join("-" if part is None else f"{len(part)}:{part}" for part in parts)
    return LockKey(LockNamespace.CHECK_OWNER, key)


class IReadCheckRepository(Protocol):
    def for_project(self, project_id: str, transaction: ReadTransaction | None = None) -> ProjectChecks: ...

    def get(self, owner: CheckOwner) -> Collection: ...


class IWriteCheckRepository(IReadCheckRepository, Protocol):
    def for_update(self, owner: CheckOwner, transaction: LockedTransaction) -> Collection: ...

    def replace_local(
        self,
        owner: CheckOwner,
        revision: int,
        rows: tuple[Definition, ...],
        change: ConfigChange,
        transaction: Transaction,
    ) -> Collection: ...


@domain_model
@dataclass(frozen=True)
class CheckEdit:
    """Create with a definition alone, remove with a slug alone, replace with both."""

    revision: int
    slug: str | None = None
    definition: Definition | None = None

    def apply(self, current: Collection, scope: CheckScope) -> tuple[Definition, ...]:
        if current.revision != self.revision:
            raise StaleChecks(current.revision)
        local = {row.slug: row for row in current.local}
        if self.slug is not None:
            validate_slug(self.slug)
            if self.definition and self.definition.slug != self.slug:
                raise InvalidCheck("slug")
            if local.pop(self.slug, None) is None:
                raise CheckNotFound
        if self.definition:
            if scope == "workspace" and self.definition.policy != "always":
                raise InvalidCheck("policy")
            if self.definition.slug in local:
                raise CheckExists
            local[self.definition.slug] = self.definition
        elif self.slug is None:
            raise InvalidCheck("slug")
        return tuple(local[key] for key in sorted(local))

    def diff(self, current: Collection) -> tuple[FieldChange, ...]:
        """Report local membership and policy; a command edit names only the field."""
        before = next((row for row in current.local if row.slug == self.slug), None)
        after = self.definition
        if before is None:
            assert after is not None
            return (FieldChange(f"local.{after.slug}", None, {"policy": after.policy}),)
        path = f"local.{before.slug}"
        if after is None:
            return (FieldChange(path, {"policy": before.policy}, None),)
        changes: list[FieldChange] = []
        if before.command != after.command:
            changes.append(FieldChange(f"{path}.command", None, None))
        if before.policy != after.policy:
            changes.append(FieldChange(f"{path}.policy", before.policy, after.policy))
        return tuple(changes)


class CheckAuthoring:
    """One tenant transaction spans the active-owner lock, local edit and resulting view."""

    def __init__(self, checks: IWriteCheckRepository, transactions: IHubTransactions, clock: IClock) -> None:
        self._checks = checks
        self._transactions = transactions
        self._clock = clock

    def edit(self, owner: CheckOwner, edit: CheckEdit, ctx: ChangeContext) -> Collection:
        with self._transactions.begin() as unit:
            transaction = unit.lock_set(keys=[checks_owner_lock(owner)])
            current = self._checks.for_update(owner, transaction)
            rows = edit.apply(current, owner.scope())
            if rows == current.local:
                return current
            kind, key = owner.history_key()
            change = ConfigChange.of(
                ctx,
                kind,
                key,
                current.revision + 1,
                ChangeOp.EDIT,
                edit.diff(current),
                self._clock.now(),
                project_id=owner.project_id,
            )
            return self._checks.replace_local(owner, current.revision, rows, change, transaction)
