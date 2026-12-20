"""What the latest registration reply answered — the hub's version and window, and the gates it reports as not
enforceable — held for the process alone, never stored, since every registration answers them afresh."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.hub.client import HubVersionWindow, RegistrationReply, UnenforceableGate


@domain_model
@dataclass(frozen=True)
class HubVersion:
    """The hub's version, its window, and the gates it flags — each ``None`` until a hub that names it answers."""

    hub_version: str | None = None
    window: HubVersionWindow | None = None
    unenforceable_gates: tuple[UnenforceableGate, ...] | None = None


class ICurrentHubVersion(Protocol):
    def current(self) -> HubVersion: ...


class HubVersionHolder:
    """The process-lifetime :class:`ICurrentHubVersion`, written by the registration step and read by the status."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current = HubVersion()

    def current(self) -> HubVersion:
        with self._lock:
            return self._current

    def hold(self, reply: RegistrationReply) -> None:
        with self._lock:
            self._current = HubVersion(
                hub_version=reply.hub_version, window=reply.window, unenforceable_gates=reply.unenforceable_gates
            )


_current_hub_version_conforms: type[ICurrentHubVersion] = HubVersionHolder
