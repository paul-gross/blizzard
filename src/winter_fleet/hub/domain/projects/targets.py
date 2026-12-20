"""A chunk's repository targets: the branch each repository its project links is started from and landed into.

A repository's **effective branch** for a chunk is the one the chunk captured, else its link's own branch, else its
record's ``base_branch``. A chunk captures each repository once — at its claim, or a delivery resolving one the claim
did not — so a later link edit reaches only chunks yet to capture it. Read-only paths fall back to the live branch."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryId,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from winter_fleet.hub.domain.projects.links import IReadProjectLinks, RepositoryLink
from winter_fleet.hub.domain.projects.model import ProjectId


@domain_model
@dataclass(frozen=True)
class BranchTarget:
    """One repository's branch for one chunk: ``inherited`` when it is the repository record's own, not the link's
    override. ``captured_at`` is when the chunk captured it, ``None`` while it is a live preview."""

    repository_id: RepositoryId
    base_branch: str
    inherited: bool
    captured_at: datetime | None = None
    history: str = "any"

    def captured(self, at: datetime) -> BranchTarget:
        """This target as the chunk captures it at ``at``."""
        return replace(self, captured_at=at)


type Targets = Mapping[RepositoryId, BranchTarget]


def live_targets(
    links: Iterable[RepositoryLink], records: Mapping[RepositoryId, ConfiguredRepository]
) -> dict[RepositoryId, BranchTarget]:
    """Each standing link's live target, for a linked record that is enabled: the link's own branch, else the
    record's."""
    targets: dict[RepositoryId, BranchTarget] = {}
    for link in links:
        record = records.get(link.repository_id)
        if record is None or record.retired_at is not None:
            continue
        targets[link.repository_id] = BranchTarget(
            link.repository_id,
            link.effective_base_branch(record),
            inherited=link.base_branch is None,
            history=record.fields.history,
        )
    return targets


def effective_targets(captured: Targets, live: Targets) -> dict[RepositoryId, BranchTarget]:
    """A chunk's effective targets: each captured one, else the live one."""
    return {**live, **captured}


def names_override(targets: Targets) -> bool:
    """Whether any of ``targets`` is a project link's own branch rather than its repository record's."""
    return any(not target.inherited for target in targets.values())


def prepared_at(targets: Targets, prepared: Mapping[str, str | tuple[str, str]] | None) -> bool:
    """Whether environments ``prepared`` at these branches, by repository id, stand at ``targets``: the same branch
    for the same repositories. ``None`` is a runner that names no targets, which stands at them only when none is an
    override — it prepares every repository at its workspace's own branch."""
    if prepared is None:
        return not names_override(targets)
    if set(targets) != set(prepared):
        return False
    return all(
        (
            target.base_branch == prepared[key]
            if isinstance(prepared[key], str)
            else (target.base_branch, target.history) == prepared[key]
        )
        for key, target in targets.items()
    )


def unoffered_without_targets(targets: Mapping[str, Targets]) -> frozenset[str]:
    """The ids of the chunks, among ``targets``'s effective targets by chunk id, a runner that names no targets is
    never offered: those its environments would not stand at (:func:`prepared_at` with ``None``), since it would start
    the work on its workspace's own branch."""
    return frozenset(chunk_id for chunk_id, chunk_targets in targets.items() if not prepared_at(chunk_targets, None))


def branches(targets: Targets) -> dict[str, str]:
    """``targets`` as the branch of each repository id, the shape delivery's resolution reads."""
    return {repository_id: target.base_branch for repository_id, target in targets.items()}


def with_records(
    targets: Targets, records: Mapping[RepositoryId, ConfiguredRepository]
) -> list[tuple[BranchTarget, ConfiguredRepository]]:
    """Each of ``targets`` with its repository record, ordered by slug — what every projection of a chunk's targets
    renders. A target with no record in ``records`` is left out: nothing names it."""
    paired = [(target, record) for target in targets.values() if (record := records.get(target.repository_id))]
    return sorted(paired, key=lambda pair: pair[1].slug)


@domain_model
@dataclass(frozen=True)
class TargetChunk:
    """The chunk whose targets are read: its id and the project whose links it reads live."""

    chunk_id: str
    project_id: ProjectId | None


class IReadChunkTargets(Protocol):
    """Reads of the targets chunks captured, within one tenant."""

    def captured_for(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, dict[RepositoryId, BranchTarget]]:
        """Each chunk's captured targets by repository id; a chunk that captured none is dropped. Read in
        ``transaction`` when given."""
        ...


class IWriteChunkTargets(IReadChunkTargets, Protocol):
    def capture(
        self, chunk_id: str, targets: Sequence[BranchTarget], *, transaction: LockedTransaction
    ) -> dict[RepositoryId, BranchTarget]:
        """Insert each of ``targets`` the chunk has not captured yet, in ``transaction``, which locks the chunk; a
        captured target is never rewritten. Answers every target the chunk holds afterwards."""
        ...


class ChunkTargets:
    """The one home of "a chunk's effective targets": the read every caller makes."""

    def __init__(
        self, *, targets: IReadChunkTargets, links: IReadProjectLinks, records: IReadRepositoryRecordRepository
    ) -> None:
        self._targets = targets
        self._links = links
        self._records = records

    def live_for(self, project_ids: Iterable[ProjectId | None]) -> dict[ProjectId, dict[RepositoryId, BranchTarget]]:
        """Each project's live targets, in a bounded number of reads (``bzh:bulk-reconstitution``)."""
        ids = sorted({project_id for project_id in project_ids if project_id is not None})
        if not ids:
            return {}
        links = self._links.repositories_of_projects(ids)
        linked = sorted({link.repository_id for rows in links.values() for link in rows})
        records = self._records.get_many(linked) if linked else {}
        return {project_id: live_targets(links.get(project_id, []), records) for project_id in ids}

    def effective_for(self, chunks: Sequence[TargetChunk]) -> dict[str, dict[RepositoryId, BranchTarget]]:
        """Each chunk's effective targets, read without writing, in a bounded number of reads."""
        if not chunks:
            return {}
        live = self.live_for(chunk.project_id for chunk in chunks)
        captured = self.captured_for([chunk.chunk_id for chunk in chunks])
        return {
            chunk.chunk_id: effective_targets(
                captured.get(chunk.chunk_id, {}), live.get(chunk.project_id, {}) if chunk.project_id else {}
            )
            for chunk in chunks
        }

    def captured_for(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, dict[RepositoryId, BranchTarget]]:
        """:meth:`IReadChunkTargets.captured_for`."""
        return self._targets.captured_for(chunk_ids, transaction=transaction)

    def effective(
        self, chunk: TargetChunk, *, transaction: Transaction | None = None
    ) -> dict[RepositoryId, BranchTarget]:
        """:meth:`effective_for` for one chunk, its captured targets read in ``transaction`` when given one."""
        captured = self._targets.captured_for([chunk.chunk_id], transaction=transaction).get(chunk.chunk_id, {})
        live = self.live_for([chunk.project_id]).get(chunk.project_id, {}) if chunk.project_id else {}
        return effective_targets(captured, live)


class ChunkTargetCapture:
    """The capture of a chunk's targets: the write a claim or a delivery makes, over the read service's effective
    targets."""

    def __init__(self, *, reads: ChunkTargets, targets: IWriteChunkTargets) -> None:
        self._reads = reads
        self._targets = targets

    def capture_prepared(
        self,
        chunk: TargetChunk,
        prepared: Mapping[str, str | tuple[str, str]] | None,
        *,
        at: datetime,
        transaction: LockedTransaction,
    ) -> dict[RepositoryId, BranchTarget] | None:
        """A claim's capture: read the chunk's effective targets once in ``transaction``, which locks the chunk, and
        capture exactly those when environments ``prepared`` stand at them (:func:`prepared_at`). Answers the targets
        checked and captured; ``None``, capturing nothing, when the environments are stale."""
        checked = self._reads.effective(chunk, transaction=transaction)
        if not prepared_at(checked, prepared):
            return None
        fresh = [target.captured(at) for target in checked.values() if target.captured_at is None]
        self._targets.capture(chunk.chunk_id, fresh, transaction=transaction)
        return {**checked, **{target.repository_id: target for target in fresh}}

    def capture(
        self, chunk_id: str, targets: Iterable[BranchTarget], *, at: datetime, transaction: LockedTransaction
    ) -> dict[RepositoryId, BranchTarget]:
        """Capture ``targets`` at ``at`` where the chunk has none yet, in ``transaction``. Answers the chunk's captured
        targets — a repository captured earlier keeps its first value."""
        return self._targets.capture(chunk_id, [target.captured(at) for target in targets], transaction=transaction)
