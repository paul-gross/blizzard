"""The packaged workspace-prompt samples in a selected command graph."""

from blizzard.foundation.registry.interface import Lifetime, Registry
from blizzard.runner.harness.workspace_prompts import PACKAGED, PackagedWorkspacePrompts


def packaged_workspace_prompts() -> PackagedWorkspacePrompts:
    return PACKAGED


def register(registry: Registry) -> None:
    registry.factory(packaged_workspace_prompts, lifetime=Lifetime.COMMAND)
