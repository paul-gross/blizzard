"""What marks an environment as a fleet session's, and the hub access such a session never inherits."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from winter_fleet.foundation.setting_names import HUB_TENANT, HUB_URL

#: Set, to any value, in every session the fleet launches.
FLEET_MARK: Final = "WR_FLEET"
#: The hub credential a fleet session may be handed.
HUB_TOKEN: Final = "WH_TOKEN"
#: Every name that carries a hub credential or address, the deprecated spellings among them.
HUB_ACCESS_VARIABLES: Final[frozenset[str]] = frozenset({HUB_TOKEN, *HUB_URL.envvars, *HUB_TENANT.envvars})


def fleet_session(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` as a fleet session's that has no access to the hub: marked, with every hub access name removed."""
    return {**{name: value for name, value in environ.items() if name not in HUB_ACCESS_VARIABLES}, FLEET_MARK: "1"}


def is_fleet_session(environ: Mapping[str, str]) -> bool:
    return bool(environ.get(FLEET_MARK))


def person_session(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` with neither the mark nor a fleet session's credential, so a person acts with their own sign-in."""
    return {name: value for name, value in environ.items() if name not in (FLEET_MARK, HUB_TOKEN)}


__all__ = [
    "FLEET_MARK",
    "HUB_ACCESS_VARIABLES",
    "HUB_TOKEN",
    "fleet_session",
    "is_fleet_session",
    "person_session",
]
