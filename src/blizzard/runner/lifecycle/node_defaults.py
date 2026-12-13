"""Runner fallbacks for fields a graph node leaves unset."""

from dataclasses import dataclass

from blizzard.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class RunnerNodeDefaults:
    retries_max: int = 2
    checks_timeout_seconds: int = 600
