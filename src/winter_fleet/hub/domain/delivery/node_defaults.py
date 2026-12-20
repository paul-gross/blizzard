"""The hub's node defaults — what a hub node falls back to where its graph authored no value of its own.

Every fallback resolves through one chain: the node's authored value, else the hub's ``[node_defaults]`` setting, else
that setting's built-in default. The setting is read live, once per pass or request, so an edit through the admin
settings reaches a graph minted before it on the next pass."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class HubNodeDefaults:
    """The hub-wide fallbacks a node's unauthored values resolve to."""

    #: Kick-backs a visit may take before the chunk escalates, where the node sets no ``bounce_cap``.
    bounce_cap: int
    #: How often a pending hub command node is polled, where the node sets no ``poll_interval_seconds``.
    poll_interval: timedelta
    #: How long a pending hub command node is polled before its final pass, where the node sets no
    #: ``poll_timeout_seconds``.
    poll_timeout: timedelta
    #: How many turns in a row cut off send a visit to a person on its next, where the node sets no ``stuck_after``.
    stuck_after: int
    #: The least poll interval of a visit parked awaiting merge, where the node sets no ``park_poll_floor_seconds``.
    park_poll_floor: timedelta
    #: The bound on one turn of a hub node's action, where the node sets no ``action_timeout_seconds``.
    action_timeout: timedelta
    #: How many times landing reruns a failed inherited check on one head, where the node sets no ``ci_reruns``.
    ci_reruns: int

    def bounce_cap_of(self, authored: int | None) -> int:
        """A node's bounce cap: its ``authored`` one, else the hub's."""
        return authored if authored is not None else self.bounce_cap

    def stuck_after_of(self, authored: int | None) -> int:
        """A node's stuck threshold: its ``authored`` one, else the hub's."""
        return authored if authored is not None else self.stuck_after

    def park_poll_floor_of(self, authored: int | None) -> timedelta:
        """A node's parked poll floor: its ``authored`` seconds, else the hub's floor."""
        return timedelta(seconds=authored) if authored is not None else self.park_poll_floor

    def action_timeout_of(self, authored: int | None) -> timedelta:
        """A node's action timeout: its ``authored`` seconds, else the hub's action pass bound."""
        return timedelta(seconds=authored) if authored is not None else self.action_timeout

    def ci_reruns_of(self, authored: int | None) -> int:
        """A node's inherited-failure rerun count: its ``authored`` one, else the hub's."""
        return authored if authored is not None else self.ci_reruns


class LiveNodeDefaults:
    """The hub's node defaults, read live: read once per pass or request, then handed down."""

    def __init__(self, read: Callable[[], HubNodeDefaults]) -> None:
        self._read = read

    def current(self) -> HubNodeDefaults:
        return self._read()
