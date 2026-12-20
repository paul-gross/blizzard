"""FILL across the runner's bindings — one shared agent count, claimed in the hub's ready-queue order."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.environments.free import IWorkspaceFreeEnvironment
from winter_fleet.runner.hub.client import BindingDeclaration
from winter_fleet.runner.hub.served_projects import IReadServedProjectsRepository
from winter_fleet.runner.lifecycle.claim import ClaimConfig, ClaimContext, ClaimStores, ReadyQueue
from winter_fleet.runner.lifecycle.model import free_slots, open_lease_count
from winter_fleet.runner.lifecycle.routing import routing_map

_log = get_logger("winter_fleet.runner.loop")


class FillStores(ClaimStores, Protocol):
    @property
    def served_projects(self) -> IReadServedProjectsRepository: ...


class FillConfig(ClaimConfig, Protocol):
    @property
    def bindings(self) -> tuple[BindingDeclaration, ...] | None: ...
    @property
    def agents(self) -> int: ...


class FillContext(ClaimContext, Protocol):
    @property
    def stores(self) -> FillStores: ...
    @property
    def config(self) -> FillConfig: ...
    @property
    def free_environments(self) -> IWorkspaceFreeEnvironment: ...


@dataclass(frozen=True)
class BindingFill:
    """Fill the runner's one agent count from the hub's ready queue. Each free agent sends one peek naming every
    routed project whose workspace has a free environment, and claims the returned chunk into that project's workspace;
    the hub's queue order alone picks the project. A workspace that proves out of environments drops its projects for
    the rest of the tick; a larger unsatisfied request drops only its project. Nothing is claimed while two bindings
    resolve to one project."""

    ctx: FillContext

    def fill(self, *, shell_only: bool = False) -> None:
        ctx = self.ctx
        routing = routing_map(ctx.config.bindings or (), ctx.stores.served_projects.served_projects_answer())
        if routing.conflicts:
            _log.warning(
                "no claims — two bindings resolve to one project",
                runner_name=ctx.config.runner_name,
                conflicts=[(c.project_id, list(c.entries)) for c in routing.conflicts],
            )
            return
        active = routing.claims()
        agents_free = free_slots(ctx.config.agents, open_lease_count(ctx.stores.environments.open_lease_holds()))
        while agents_free > 0:
            # Only a hint — acquisition stays authoritative under the pool lock.
            ready = tuple(b for b in active if ctx.free_environments.has_free_environment(b.workspace_id))
            if not ready:
                return
            # Peek per attempt, not once per fill — the single-entry peek response leaves no cache to reuse.
            queue = ReadyQueue.peeked(ctx, ready, shell_only=shell_only)
            if queue.claim_one():
                agents_free -= 1
            elif queue.env_bound_workspace_id is not None:
                active = tuple(b for b in active if b.workspace_id != queue.env_bound_workspace_id)
            elif queue.env_bound_project_id is not None:
                active = tuple(b for b in active if b.project_id != queue.env_bound_project_id)
            else:
                return
