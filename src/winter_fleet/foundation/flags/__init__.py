"""Feature flags: the registry file's parser, and the resolved :class:`Flags` code reads a flag through."""

from winter_fleet.foundation.flags.flags import (
    FlagNotReadable,
    FlagOffError,
    FlagResolution,
    Flags,
    FlagSide,
    IgnoredOverride,
    UnknownFlag,
    resolve_flags,
    side_answers,
    warn_ignored_flags,
)
from winter_fleet.foundation.flags.guard import FlagGuarded, without_off_fields
from winter_fleet.foundation.flags.keys import HeldKey, held_keys, resolve_for_keys, warn_held_keys
from winter_fleet.foundation.flags.overrides import parse_overrides
from winter_fleet.foundation.flags.registry import FlagRegistry, FlagRegistryError, FlagScope, LiveFlag

__all__ = [
    "FlagGuarded",
    "FlagNotReadable",
    "FlagOffError",
    "FlagRegistry",
    "FlagRegistryError",
    "FlagResolution",
    "FlagScope",
    "FlagSide",
    "Flags",
    "HeldKey",
    "IgnoredOverride",
    "LiveFlag",
    "UnknownFlag",
    "held_keys",
    "parse_overrides",
    "resolve_flags",
    "resolve_for_keys",
    "side_answers",
    "warn_held_keys",
    "warn_ignored_flags",
    "without_off_fields",
]
