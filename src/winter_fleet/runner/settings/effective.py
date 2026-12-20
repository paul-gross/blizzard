"""The row a setting shows, decided from one record snapshot: whether it is stated or at its default, which entry
says so, and where its value comes from. Pure — the registry and the runner's identity are handed in."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from winter_fleet.foundation.config_keys import ConfigRegistry, Lifetime
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_setting_source import RunnerSettingSource
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.settings.keys import runner_keys
from winter_fleet.runner.settings.ports import SettingsSnapshot

_RUNNER_PREFIX: Final = "runner[]."

# Permission mode is a separate harness override, not a value of autonomy.
_ALIAS_SUBSTITUTION: Final = {"harness_permission_mode": False}


@domain_model
@dataclass(frozen=True)
class EffectiveHostSetting:
    """A host setting's record entry and the origin of its displayed value."""

    lifetime: Lifetime
    entry: Entry | None
    source: RunnerSettingSource
    value_from: Literal["entry", "resolved"]


@domain_model
@dataclass(frozen=True)
class EffectiveRunnerSetting:
    """A setting's selected record entry and the origin of its displayed value."""

    lifetime: Lifetime
    entry: Entry | None
    provenance_key: str
    source: RunnerSettingSource
    value_from: Literal["entry", "resolved", "identity"]
    identity_value: object = None


@domain_model
@dataclass(frozen=True)
class RunnerAlias:
    """A legacy spelling and whether its entry substitutes for the replacement on reads."""

    replacement: str
    substitutes: bool = True


def runner_aliases(registry: ConfigRegistry) -> dict[str, RunnerAlias]:
    """The record-relative legacy spellings of the runner record's writable keys."""
    writable = runner_keys(registry)
    result: dict[str, RunnerAlias] = {}
    for key in registry.keys:
        if not key.deprecated or not key.path.startswith(_RUNNER_PREFIX) or key.replaced_by is None:
            continue
        alias = key.path.removeprefix(_RUNNER_PREFIX)
        replacement = key.replaced_by.removeprefix(_RUNNER_PREFIX)
        if "[]" in alias or not key.replaced_by.startswith(_RUNNER_PREFIX) or replacement not in writable:
            continue
        result[alias] = RunnerAlias(replacement, _ALIAS_SUBSTITUTION.get(alias, True))
    return result


def displayed_runner_keys(registry: ConfigRegistry) -> dict[str, Lifetime]:
    """The keys a runner's settings view shows: the writable ones, and the immutable ones that are not deprecated."""
    keys = runner_keys(registry)
    keys.update(
        {
            key.path.removeprefix(_RUNNER_PREFIX): Lifetime.IMMUTABLE
            for key in registry.keys
            if key.path.startswith(_RUNNER_PREFIX) and key.lifetime == Lifetime.IMMUTABLE and not key.deprecated
        }
    )
    return keys


def effective_host(keys: Mapping[str, Lifetime], snapshot: SettingsSnapshot) -> Mapping[str, EffectiveHostSetting]:
    """Each of ``keys`` as the host's record shows it."""
    result: dict[str, EffectiveHostSetting] = {}
    for key, lifetime in keys.items():
        entry = snapshot.entries.get(key)
        source = _source(entry)
        result[key] = EffectiveHostSetting(lifetime, entry, source, "entry" if source == "entry" else "resolved")
    return result


def effective_runner(
    keys: Mapping[str, Lifetime],
    aliases: Mapping[str, RunnerAlias],
    snapshot: SettingsSnapshot,
    *,
    runner_id: str | None,
    runner_name: str,
) -> Mapping[str, EffectiveRunnerSetting]:
    """Each of ``keys`` as a runner's record shows it: an absent key is read through its substituting alias, and the
    ``id``, and a ``name`` at its default, are the runner's identity."""
    result: dict[str, EffectiveRunnerSetting] = {}
    for key, lifetime in keys.items():
        selected = key
        entry = snapshot.entries.get(key)
        if entry is None:
            for alias, metadata in aliases.items():
                if metadata.replacement == key and metadata.substitutes and alias in snapshot.entries:
                    selected = alias
                    entry = snapshot.entries[alias]
                    break
        source = _source(entry)
        # An alias's value is in its legacy spelling, so only the key's own entry is shown as it is written.
        value_from: Literal["entry", "resolved", "identity"] = (
            "entry" if source == "entry" and selected == key else "resolved"
        )
        identity_value: object = None
        if key == "id":
            value_from, identity_value = "identity", runner_id
        elif key == "name" and source == "default":
            value_from, identity_value = "identity", runner_name
        result[key] = EffectiveRunnerSetting(lifetime, entry, selected, source, value_from, identity_value)
    return result


def _source(entry: Entry | None) -> RunnerSettingSource:
    """Stated, or at its default: an absent entry and one marked at default both read as the default."""
    return "entry" if entry is not None and not entry.at_default else "default"
