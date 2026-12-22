"""The arguments each generation of the ``winter`` CLI takes for the steps of a reset (package-private)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from winter_fleet.foundation.roles import adapter_model

#: The one unavailable-runtime reason that is no fault; ``service down`` reports any other itself.
_NO_SERVICE_PROVIDER = "no service provider is configured"


@adapter_model
@dataclass(frozen=True)
class WinterCommands:
    """One generation's commands. ``create``, ``fetch``, ``checkout``, ``disconnect``, ``service_down`` and
    ``provision`` are followed by the environment, ``reset`` by a worktree and a ref; the rest are whole.
    ``binds_services`` reads what ``service_probe`` prints."""

    refresh_standalones: tuple[str, ...]
    create: tuple[str, ...]
    fetch: tuple[str, ...]
    checkout: tuple[str, ...]
    disconnect: tuple[str, ...]
    reset: tuple[str, ...]
    worktrees: tuple[str, ...]
    provision: tuple[str, ...]
    service_down: tuple[str, ...]
    service_probe: tuple[str, ...]
    binds_services: Callable[[str], bool]


def _service_slot_bound(raw: str) -> bool:
    return any(slot.get("slot") == "service" and slot.get("bound") for slot in json.loads(raw))


def _service_provider_configured(raw: str) -> bool:
    return json.loads(raw)["runtime"]["unavailable"] != _NO_SERVICE_PROVIDER


#: The Python CLI.
WINTER = WinterCommands(
    refresh_standalones=("ws", "pull", "--standalone"),
    create=("ws", "init"),
    fetch=("ws", "fetch"),
    checkout=("ws", "checkout"),
    disconnect=("ws", "disconnect"),
    reset=("ws", "reset"),
    worktrees=("ws", "worktrees", "--json"),
    provision=("provision",),
    service_down=("service", "down"),
    service_probe=("capabilities", "--json"),
    binds_services=_service_slot_bound,
)

#: The Rust CLI, whose ``env reset`` refuses the changes and unpublished commits a previous tenant leaves.
WINTER_WORKSPACE = WinterCommands(
    refresh_standalones=("workspace", "pull", "--standalone"),
    create=("workspace", "env", "create"),
    fetch=("workspace", "fetch"),
    checkout=("workspace", "checkout"),
    disconnect=("workspace", "disconnect"),
    reset=("workspace", "reset"),
    worktrees=("workspace", "inspect", "worktrees", "--json"),
    provision=("workspace", "provision"),
    service_down=("workspace", "service", "down"),
    service_probe=("workspace", "env", "show", "workspace", "--json"),
    binds_services=_service_provider_configured,
)
