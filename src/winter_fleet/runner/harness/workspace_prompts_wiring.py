"""The packaged workspace-prompt samples in a selected command graph."""

from winter_fleet.foundation.registry.interface import Lifetime, Registry
from winter_fleet.runner.harness.workspace_prompts import PACKAGED, PackagedWorkspacePrompts


def packaged_workspace_prompts() -> PackagedWorkspacePrompts:
    return PACKAGED


def register(registry: Registry) -> None:
    registry.factory(packaged_workspace_prompts, lifetime=Lifetime.COMMAND)
