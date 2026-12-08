"""The lifecycle area's aliases onto the host store adapters it is handed, the host's lane drain, present or absent,
and each runner child's environment release."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from blizzard.runner.lifecycle.artifacts import IReadGraphArtifactRepository, IWriteGraphArtifactRepository
from blizzard.runner.lifecycle.daemon_liveness import IReadDaemonLivenessRepository, IWriteDaemonLivenessRepository
from blizzard.runner.lifecycle.host_lane_drain import HostLaneDrain
from blizzard.runner.lifecycle.internal.runner_release import environment_release
from blizzard.runner.lifecycle.judgement.checks import IReadCheckRepository, IWriteCheckRepository
from blizzard.runner.lifecycle.judgement.git_commit_declaration import (
    GitCommitDeclarationService,
    IWriteGitCommitDeclarationRepository,
)
from blizzard.runner.lifecycle.takeover import IReadTakeoverRepository, IWriteTakeoverRepository, TakeoverService
from blizzard.runner.store_label import RUNNER_STORE

#: What answers a resolution of the lane drain on a host with no hub client of its own.
HOST_LANE_DRAIN_ABSENT = "host lane drain"


def register_host_infrastructure(registry: Registry, *, registered: bool) -> None:
    drain = None
    if registered:
        drain = registry.service(HostLaneDrain, lifetime=Lifetime.PROCESS)
    else:
        registry.absent(port(HostLaneDrain), lifetime=Lifetime.PROCESS, label=HOST_LANE_DRAIN_ABSENT)
    registry.optional(port(HostLaneDrain), drain, lifetime=Lifetime.PROCESS)


def register_runner_release(registry: Registry) -> None:
    """Each runner child's environment release, over its registered environment store."""
    registry.factory(environment_release, lifetime=Lifetime.RUNNER)


def register_host_store_ports(
    registry: Registry,
    graph_artifacts: Ref[IWriteGraphArtifactRepository],
    daemon_liveness: Ref[IWriteDaemonLivenessRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadGraphArtifactRepository), graph_artifacts)
    registry.alias(port(IWriteGraphArtifactRepository), graph_artifacts)
    registry.alias(port(IReadDaemonLivenessRepository), daemon_liveness)
    registry.alias(port(IWriteDaemonLivenessRepository), daemon_liveness)


def register_runner_store_ports(
    registry: Registry,
    checks: Ref[IWriteCheckRepository],
    git_commit_declarations: Ref[IWriteGitCommitDeclarationRepository],
    takeover: Ref[IWriteTakeoverRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadCheckRepository), checks)
    registry.alias(port(IWriteCheckRepository), checks)
    registry.alias(port(IWriteGitCommitDeclarationRepository), git_commit_declarations)
    registry.alias(port(IReadTakeoverRepository), takeover)
    registry.alias(port(IWriteTakeoverRepository), takeover)


def served_graph_artifacts(graph_artifacts: IReadGraphArtifactRepository) -> IReadGraphArtifactRepository | None:
    return graph_artifacts


def register_served(registry: Registry) -> None:
    """The host's graph artifacts as the served app reads them."""
    registry.factory(served_graph_artifacts, lifetime=Lifetime.PROCESS)


def register_store_free(registry: Registry) -> None:
    """Declare this area's store ports on a graph with no store: the graph artifacts ``None``, the takeovers absent."""
    registry.optional(port(IReadGraphArtifactRepository), None, lifetime=Lifetime.PROCESS)
    registry.absent(port(IReadTakeoverRepository), lifetime=Lifetime.RUNNER, label=RUNNER_STORE)


def register_host_free(registry: Registry) -> None:
    """Declare each runner child's commit-declaration and takeover services unsupplied, for the host-free graph."""
    registry.factory(
        unsupplied(GitCommitDeclarationService, label="git-commit declaration service"), lifetime=Lifetime.RUNNER
    )
    registry.factory(unsupplied(TakeoverService, label="takeover service"), lifetime=Lifetime.RUNNER)
