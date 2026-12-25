"""SQLAlchemy adapter for the declarative apply (package-private).

The writes run in the caller's unit, which declared the plan's keyed locks, through the same per-operation bodies the
per-record adapters run; the first refusal raises out of the unit and rolls the whole apply back
(``bzh:config-apply``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from winter_fleet.hub.domain.cadence.model import Cadence, CadenceSlugTakenError
from winter_fleet.hub.domain.config.apply import (
    ApplyEntryRefused,
    IConfigApplyWriter,
    PlannedPosition,
    PlannedWrite,
    UrgencyReferenceGuard,
)
from winter_fleet.hub.domain.config.changes import ChangeOp, ConfigChange
from winter_fleet.hub.domain.config.credential_naming import credential_lock
from winter_fleet.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialAuthorityTaken,
    CredentialEntryTaken,
    CredentialSlugTaken,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeOriginTaken, ForgeSlugTaken, forge_lock
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    RepositoryCoordinateTaken,
    RepositorySlugTaken,
)
from winter_fleet.hub.domain.config.work_sources import (
    ConfiguredWorkSource,
    WorkSourceLocatorTaken,
    WorkSourceSlugTaken,
)
from winter_fleet.hub.domain.garden.routines import SCOPES_FIELD, Routine, RoutineSlugTakenError
from winter_fleet.hub.domain.garden.scopes import Scope, ScopeSlugTakenError
from winter_fleet.hub.domain.kernel.locks import LockKey
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.links import RepositoryLink, SourceLink
from winter_fleet.hub.domain.projects.model import Project, ProjectId, ProjectSlugTaken
from winter_fleet.hub.domain.projects.order import LandingOrderConflict
from winter_fleet.hub.domain.urgency.declarations import SettingsWrite, UrgencyOrderWrite, UrgencyWrite
from winter_fleet.hub.domain.urgency.model import UrgencySlugTaken
from winter_fleet.hub.domain.urgency.order import UrgencyOrderConflict

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import cadence_store as cadence_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import credential_record_store as credential_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import forge_record_store as forge_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import project_link_store as link_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import project_store as project_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import repository_record_store as repository_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import routine_store as routine_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import scope_store as scope_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import tenant_settings_store as settings_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import urgency_store as urgency_writes

# A declared exception of bzh:sibling-adapter-independence: config apply writes every config fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import work_source_record_store as work_source_writes
from winter_fleet.hub.store.internal.landing_seqs import require_landing_seq
from winter_fleet.hub.store.schema import project_repository_positions
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of
from winter_fleet.hub.store.transactions import connection_for

#: What a write's in-transaction checks raise; each is located at its document entry.
_REFUSALS = (
    ConfigFieldError,
    ConfigRevisionConflict,
    ForgeSlugTaken,
    ForgeOriginTaken,
    WorkSourceSlugTaken,
    WorkSourceLocatorTaken,
    RepositorySlugTaken,
    RepositoryCoordinateTaken,
    RoutineSlugTakenError,
    CadenceSlugTakenError,
    ScopeSlugTakenError,
    ProjectSlugTaken,
    LandingOrderConflict,
    UrgencyOrderConflict,
)


def _taken(record: object) -> Exception:
    """The refusal a create that lost its name to a concurrent one reads as."""
    if isinstance(record, ConfiguredForge):
        return ForgeSlugTaken(record.slug)
    if isinstance(record, ConfiguredWorkSource):
        return WorkSourceSlugTaken(record.slug)
    if isinstance(record, Routine):
        return RoutineSlugTakenError(record.slug)
    if isinstance(record, Cadence):
        return CadenceSlugTakenError(record.slug)
    if isinstance(record, Scope):
        return ScopeSlugTakenError(record.name)
    if isinstance(record, Project):
        return ProjectSlugTaken(record.slug)
    if isinstance(record, UrgencyWrite):
        return UrgencySlugTaken(record.urgency.slug, retired=False)
    if isinstance(record, SourceLink | RepositoryLink):
        return ConfigRevisionConflict(record.LABEL, f"{record.project_id}/{record.target()}", current=record.revision)
    assert isinstance(record, ConfiguredRepository)
    return RepositorySlugTaken(record.slug)


class ConfigApplyStore:
    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def apply(
        self,
        writes: Sequence[PlannedWrite],
        *,
        transaction: LockedTransaction,
        positions: Sequence[PlannedPosition] = (),
        guards: Sequence[UrgencyReferenceGuard] = (),
    ) -> None:
        conn = connection_for(self._store, transaction)
        for key in _relied_on(writes):
            connection_for(self._store, transaction, key=key)
        if (stale := urgency_writes.stale_revision(conn, guards)) is not None:
            guard, current = stale
            moved = ConfigRevisionConflict("urgency", guard.slug, current=current)
            raise ApplyEntryRefused(guard.section, guard.index, moved)
        order = _UrgencyOrderSeq()
        for write in writes:
            try:
                if write.verdict is not None:
                    raise write.verdict
                self._run(conn, write, order)
            except IntegrityError as exc:  # a concurrent create won the race
                cause = _taken(write.record)
                raise ApplyEntryRefused(write.section, write.index, cause) from exc
            except (CredentialSlugTaken, CredentialAuthorityTaken) as exc:
                raise ApplyEntryRefused(write.section, write.index, CredentialEntryTaken(exc)) from exc
            except _REFUSALS as exc:
                raise ApplyEntryRefused(write.section, write.index, exc) from exc
        for project_positions in _by_project(positions):
            try:
                _append_positions(conn, project_positions)
            except _REFUSALS as exc:
                entry = project_positions[0]
                raise ApplyEntryRefused(entry.section, entry.index, exc) from exc

    @staticmethod
    def _run(conn: Connection, write: PlannedWrite, order: _UrgencyOrderSeq) -> None:
        record, change, from_revision = write.record, write.change, write.from_revision
        lifecycle = change.op in (ChangeOp.RETIRE, ChangeOp.ENABLE)
        retired = change.op is ChangeOp.RETIRE
        if isinstance(record, UrgencyWrite | UrgencyOrderWrite | SettingsWrite):
            _run_urgency(conn, record, from_revision, change, order)
        elif isinstance(record, ConfiguredCredential):
            _run_credential(conn, record, from_revision, change, lifecycle=lifecycle, retired=retired)
        elif isinstance(record, ConfiguredForge):
            if from_revision is None:
                forge_writes.insert_forge(conn, record, change)
            elif lifecycle:
                forge_writes.record_forge_lifecycle(
                    conn,
                    record,
                    retired=retired,
                    from_revision=from_revision,
                    at=change.recorded_at,
                    by=change.actor,
                    change=change,
                )
            else:
                old_slug = next((d.old for d in change.diff if d.field == "slug" and isinstance(d.old, str)), None)
                forge_writes.update_forge(conn, record, from_revision, old_slug, change)
        elif isinstance(record, Scope):
            _run_scope(conn, record, from_revision, change, lifecycle=lifecycle, retired=retired)
        elif isinstance(record, Routine):
            _run_routine(conn, record, from_revision, change, lifecycle=lifecycle, retired=retired)
        elif isinstance(record, Cadence):
            _run_cadence(conn, record, from_revision, change, lifecycle=lifecycle, retired=retired)
        elif isinstance(record, Project):
            _run_project(conn, record, from_revision, change)
        elif isinstance(record, SourceLink | RepositoryLink):
            _run_link(conn, record, from_revision, change)
        elif isinstance(record, ConfiguredWorkSource):
            if from_revision is None:
                work_source_writes.insert_record(conn, record, change)
            elif lifecycle:
                work_source_writes.record_lifecycle_fact(
                    conn,
                    record,
                    retired=retired,
                    from_revision=from_revision,
                    at=change.recorded_at,
                    by=change.actor,
                    change=change,
                )
            else:
                work_source_writes.update_record(conn, record, from_revision, None, change)
        else:
            assert isinstance(record, ConfiguredRepository)
            ConfigApplyStore._run_repository(conn, record, from_revision, change, lifecycle=lifecycle, retired=retired)

    @staticmethod
    def _run_repository(
        conn: Connection,
        record: ConfiguredRepository,
        from_revision: int | None,
        change: ConfigChange,
        *,
        lifecycle: bool,
        retired: bool,
    ) -> None:
        if from_revision is None:
            repository_writes.insert_record(conn, record, change)
        elif lifecycle:
            repository_writes.record_lifecycle_fact(
                conn,
                record,
                retired=retired,
                from_revision=from_revision,
                at=change.recorded_at,
                by=change.actor,
                change=change,
            )
        else:
            repository_writes.update_record(conn, record, from_revision, None, change)


def _relied_on(writes: Sequence[PlannedWrite]) -> set[LockKey]:
    """Every key a body of ``writes`` relies on: a forge write's forge, a credential write's credential with the forge
    and secret it names, the forge and secret a work-source or repository write names, and a link write's own key."""
    keys: set[LockKey] = set()
    for write in writes:
        record = write.record
        if isinstance(record, ConfiguredForge):
            keys.add(forge_lock(record.forge_id))
        elif isinstance(record, ConfiguredCredential):
            keys.update([*record.locks(), credential_lock(record.credential_id)])
        elif isinstance(record, ConfiguredWorkSource | ConfiguredRepository):
            keys.update(record.locks())
        elif isinstance(record, SourceLink | RepositoryLink) and (lock := record.lock()) is not None:
            keys.add(lock)
    return keys


class _UrgencyOrderSeq:
    """Whether the apply has confirmed the urgency order's sequence stands where the plan read it. Every position the
    plan lands was planned on that one sequence, and the set's lock holds every other writer off once it is confirmed,
    so it is checked once, before the first position the apply appends."""

    def __init__(self) -> None:
        self.confirmed = False

    def require(self, conn: Connection, from_seq: int) -> None:
        if not self.confirmed:
            urgency_writes.require_order_seq(conn, from_seq)
            self.confirmed = True


def _run_urgency(
    conn: Connection,
    record: UrgencyWrite | UrgencyOrderWrite | SettingsWrite,
    from_revision: int | None,
    change: ConfigChange,
    order: _UrgencyOrderSeq,
) -> None:
    """An urgency created or edited, the order set, or the default pointed elsewhere — each on what the plan read."""
    if isinstance(record, SettingsWrite):
        assert from_revision is not None
        if record.default is not None:
            urgency_writes.require_revisions(conn, [record.default])
        settings_writes.update_settings(conn, record.settings, from_revision=from_revision, change=change)
    elif isinstance(record, UrgencyOrderWrite):
        order.require(conn, record.from_seq)
        urgency_writes.require_revisions(conn, record.named)
        urgency_writes.append_positions(conn, record.facts, at=change.recorded_at, by=change.actor, change=change)
    elif from_revision is None:
        assert record.position is not None
        order.require(conn, record.order_seq)
        urgency_writes.insert_urgency(conn, record.urgency, mark=record.mark, position=record.position, change=change)
    else:
        urgency_writes.update_urgency(
            conn, record.urgency, mark=record.mark, from_revision=from_revision, change=change
        )


def _by_project(positions: Sequence[PlannedPosition]) -> list[list[PlannedPosition]]:
    """``positions`` grouped by project, each group and the positions within it in plan order."""
    grouped: dict[str, list[PlannedPosition]] = {}
    for planned in positions:
        grouped.setdefault(planned.project_id, []).append(planned)
    return list(grouped.values())


def _append_positions(conn: Connection, positions: Sequence[PlannedPosition]) -> None:
    """One landing-order fact per planned position of one project, in order, while the project's landing-order
    sequence stands where they were planned — the facts the position store's own write appends."""
    first = positions[0]
    require_landing_seq(conn, ProjectId(first.project_id), first.from_seq)
    conn.execute(
        statements_of(conn).insert_rows(
            project_repository_positions,
            [
                {
                    "project_id": planned.project_id,
                    "repository_id": planned.repository_id,
                    "position": planned.position,
                    "set_at": planned.at,
                    "set_by": planned.by,
                }
                for planned in positions
            ],
        )
    )


def _run_credential(
    conn: Connection,
    record: ConfiguredCredential,
    from_revision: int | None,
    change: ConfigChange,
    *,
    lifecycle: bool,
    retired: bool,
) -> None:
    """A credential is created, retired or enabled, or edited — an apply never moves its slug. A create or an edit runs
    in a savepoint, so one losing its slug or authority to a concurrent write reads the holder on."""
    if not lifecycle:
        try:
            with conn.begin_nested():
                if from_revision is None:
                    credential_writes.insert_credential(conn, record, change)
                else:
                    credential_writes.update_credential(conn, record, from_revision, None, change)
        except IntegrityError as exc:
            raise credential_writes.lost_race(conn, record) from exc
    else:
        assert from_revision is not None
        credential_writes.record_credential_lifecycle(
            conn,
            record,
            retired=retired,
            from_revision=from_revision,
            at=change.recorded_at,
            by=change.actor,
            change=change,
        )


def _run_scope(
    conn: Connection, record: Scope, from_revision: int | None, change: ConfigChange, *, lifecycle: bool, retired: bool
) -> None:
    if from_revision is None:
        if not scope_writes.ensure_scope(conn, (record, change)):
            raise ScopeSlugTakenError(record.slug)
    elif lifecycle:
        scope_writes.record_scope_lifecycle(
            conn,
            record,
            retired=retired,
            from_revision=from_revision,
            at=change.recorded_at,
            by=change.actor,
            change=change,
        )
    else:
        scope_writes.update_scope(conn, record, from_revision, change)


def _run_routine(
    conn: Connection,
    record: Routine,
    from_revision: int | None,
    change: ConfigChange,
    *,
    lifecycle: bool,
    retired: bool,
) -> None:
    if from_revision is None:
        routine_writes.insert_routine(conn, record, change)
    elif lifecycle:
        routine_writes.record_routine_lifecycle(
            conn,
            record,
            retired=retired,
            from_revision=from_revision,
            at=change.recorded_at,
            by=change.actor,
            change=change,
        )
    else:
        linked = next((d.new for d in change.diff if d.field == SCOPES_FIELD), None)
        if linked is None:
            routine_writes.update_routine(conn, record, from_revision, change)
        else:
            assert isinstance(linked, list)
            routine_writes.set_linked_scopes(
                conn, record, cast(list[str], linked), from_revision=from_revision, change=change
            )


def _run_cadence(
    conn: Connection,
    record: Cadence,
    from_revision: int | None,
    change: ConfigChange,
    *,
    lifecycle: bool,
    retired: bool,
) -> None:
    if from_revision is None:
        cadence_writes.insert_cadence(conn, record, change)
    elif lifecycle:
        cadence_writes.record_cadence_lifecycle(
            conn,
            record,
            retired=retired,
            from_revision=from_revision,
            at=change.recorded_at,
            by=change.actor,
            change=change,
        )
    else:
        cadence_writes.update_cadence(conn, record, from_revision, change)


def _run_project(conn: Connection, record: Project, from_revision: int | None, change: ConfigChange) -> None:
    """A project is created or edited — an apply never moves its slug."""
    if from_revision is None:
        project_writes.insert_project(conn, record, change)
    else:
        project_writes.update_project(conn, record, from_revision, None, change)


def _run_link(
    conn: Connection, record: SourceLink | RepositoryLink, from_revision: int | None, change: ConfigChange
) -> None:
    """A link is created, unlinked, relinked, or — a repository link — given or cleared its own base branch."""
    kind = link_writes.LINK_KINDS[record.KIND]
    if from_revision is None:
        link_writes.insert_link(conn, kind, record.project_id, record.target(), change)
    else:
        link_writes.record_link(conn, record, from_revision=from_revision, change=change)


_config_apply_store_conforms: type[IConfigApplyWriter] = ConfigApplyStore
