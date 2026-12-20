"""The host hub client's configuration and late-bound roster input."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.runner.hub.host_registration import IStandingRunner


@adapter_model
@dataclass(frozen=True)
class HostHubOptions:
    url: str
    token: str = field(repr=False)
    runners: Callable[[], Sequence[IStandingRunner]]
