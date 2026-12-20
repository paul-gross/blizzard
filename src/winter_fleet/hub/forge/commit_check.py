"""The garden delivery's commit check, asked of the cited repository's forge through :class:`IForgeRefs`.

The check runs in the effect writer's thread while every adapter lives on the action loop, so the read is submitted
there and waited on for at most :data:`COMMIT_CHECK_SECONDS`, the future cancelled when the wait runs out. Every case
where the forge cannot be asked or cannot say answers ``None``, degrading the commit to a well-formedness check; a
credential the forge refused is also logged at ``WARNING`` with the forge's sanitized answer."""

from __future__ import annotations

import concurrent.futures
import functools
from dataclasses import asdict
from typing import Protocol

from winter_fleet.foundation.logging import get_logger
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.forges import ConfiguredForge, IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import (
    CommitOrigin,
    IReadRepositoryRecordRepository,
    RepositoryId,
    resolve_repository,
)
from winter_fleet.hub.domain.garden.delivery.validation import CommitResolution, ICommitResolver
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.forge.budget import ForgePriority
from winter_fleet.hub.forge.landing import ForgeAuthRefused, IForgeRefs

#: The longest the writer waits on the forge for one cited commit.
COMMIT_CHECK_SECONDS = 10.0

_log = get_logger("winter_fleet.hub.forge.commit_check")


class IForgeRefsSource(Protocol):
    """Which capabilities a configured forge offers, and a repository's refs."""

    def offered(self, forge: ConfiguredForge, repository: RepositoryId | None = None) -> frozenset[Capability]: ...

    def refs(self, repository: RepositoryId, *, priority: ForgePriority) -> IForgeRefs: ...


class SeamCommitResolver:
    def __init__(
        self,
        *,
        repositories: IReadRepositoryRecordRepository,
        forge_records: IReadForgeRepository,
        links: IReadProjectLinks,
        forges: IForgeRefsSource,
        loop: ActionLoop,
        timeout: float = COMMIT_CHECK_SECONDS,
    ) -> None:
        self._repositories = repositories
        self._forge_records = forge_records
        self._links = links
        self._forges = forges
        self._loop = loop
        self._timeout = timeout

    def for_project(self, project_id: ProjectId) -> ICommitResolver:
        """The resolver of ``project_id``'s deliveries: only the repositories it links."""
        return functools.partial(self._resolve, project_id)

    def _resolve(self, project_id: ProjectId, repo: str, commit: str) -> CommitResolution | None:
        """Never raises (``ICommitResolver``'s own contract)."""
        try:
            forges = {forge.forge_id: forge for forge in self._forge_records.list_all(include_retired=True)}
            row = resolve_repository(
                CommitOrigin.of(None, repo),
                self._repositories.list_all(include_retired=False),
                forges.values(),
                linked=frozenset(link.repository_id for link in self._links.repositories_of(project_id)),
            )
            if row is None:
                return None
            if Capability.COMMITS_READ not in self._forges.offered(forges[row.fields.forge_id], row.repository_id):
                return None
            refs = self._forges.refs(row.repository_id, priority=ForgePriority.SWEEPING)
            future = self._loop.submit(refs.commit_exists(commit))
            try:
                presence = future.result(timeout=self._timeout)
            except concurrent.futures.TimeoutError:
                future.cancel()
                return None
            except ForgeAuthRefused as exc:
                _log.warning(
                    "forge refused the commit check's credential",
                    repository_id=str(row.repository_id),
                    refusal=str(exc.refusal),
                    diagnostic=asdict(exc.diagnostic),
                )
                return None
            return CommitResolution(exists=presence.exists, authored_at=presence.authored_at)
        except Exception:
            # An unrevealable secret, an unavailable forge, and a repository the credential cannot see all read as no
            # forge, like any other fault here.
            return None
