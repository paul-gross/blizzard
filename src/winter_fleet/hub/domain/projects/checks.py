"""Resolve linked commands and their captured targets in one tenant transaction."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.check_definitions import (
    CheckConfigurationError,
    Effective,
    IReadCheckRepository,
    ProjectChecks,
    RepositoryChecks,
)
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeId, IReadForgeRepository
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction
from winter_fleet.hub.domain.projects.targets import BranchTarget, ChunkTargetCapture, Targets


@domain_model
@dataclass(frozen=True)
class SelectedCheck:
    definition: Effective = field(repr=False)
    repository: RepositoryChecks | None = field(repr=False)
    branch: BranchTarget | None
    origins: tuple[str, ...]
    timeout_seconds: int


@domain_model
@dataclass(frozen=True)
class CheckPlan:
    project_id: str
    candidates: tuple[SelectedCheck, ...]
    timeout_seconds: int


def clone_origins(web_origin: str, owner: str, repo: str) -> tuple[str, ...]:
    """Preserve enterprise path prefixes; never infer SSH ports from custom web ports."""
    root = web_origin.rstrip("/")
    path = f"{owner}/{repo}.git"
    web = f"{root}/{path}"
    authority = root.partition("://")[2].partition("/")[0]
    if not authority or "@" in authority:
        raise CheckConfigurationError("Missing forge origin")
    if ":" in authority or not root.startswith("https://"):
        return (web,)
    return web, f"ssh://{root.removeprefix('https://')}/{path}"


def select_checks(
    requested: Mapping[str, int],
    project: ProjectChecks,
    branches: Targets,
    forges: Mapping[ForgeId, ConfiguredForge],
) -> tuple[SelectedCheck, ...]:
    """Group by requested name, with repository matches before the workspace match."""
    groups: dict[str, list[SelectedCheck]] = {slug: [] for slug in requested}
    for repo in sorted(project.repositories, key=lambda r: (r.repository_slug, r.repository_id)):
        for check in repo.checks:
            if check.slug not in groups:
                continue
            branch = branches.get(repo.repository_id)
            forge = forges.get(repo.forge_id)
            if branch is None or forge is None or forge.retired:
                raise CheckConfigurationError("Missing repository target")
            origins = clone_origins(forge.web_origin, repo.owner, repo.repo)
            groups[check.slug].append(SelectedCheck(check, repo, branch, origins, requested[check.slug]))
    for check in project.workspace:
        if check.slug in groups:
            groups[check.slug].append(SelectedCheck(check, None, None, (), requested[check.slug]))
    return tuple(item for group in groups.values() for item in group)


class ProjectCheckResolver:
    """Resolve one command snapshot under the chunk lock, without issuing a runner command."""

    def __init__(
        self,
        *,
        checks: IReadCheckRepository,
        targets: ChunkTargetCapture,
        forges: IReadForgeRepository,
        clock: IClock,
    ) -> None:
        self._checks = checks
        self._targets = targets
        self._forges = forges
        self._clock = clock

    def resolve(
        self, chunk_id: str, project_id: str | None, requested: Mapping[str, int], timeout: int, tx: LockedTransaction
    ) -> CheckPlan:
        if not project_id:
            raise CheckConfigurationError("Missing project")
        project = self._checks.for_project(project_id, tx)
        matching = [r for r in project.repositories if any(c.slug in requested for c in r.checks)]
        branches = self._targets.capture(
            chunk_id,
            (BranchTarget(r.repository_id, r.base_branch, r.inherited, history=r.history) for r in matching),
            at=self._clock.now(),
            transaction=tx,
        )
        forges = self._forges.get_many(sorted({r.forge_id for r in matching}), transaction=tx)
        return CheckPlan(project_id, select_checks(requested, project, branches, forges), timeout)
