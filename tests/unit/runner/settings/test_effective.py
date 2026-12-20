"""Which entry a setting's row shows, and where its value comes from."""

import pytest

from winter_fleet.foundation.config_keys import Lifetime
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.settings.effective import (
    EffectiveRunnerSetting,
    displayed_runner_keys,
    effective_host,
    effective_runner,
    runner_aliases,
)
from winter_fleet.runner.settings.ports import SettingsSnapshot


def _runner(entries: dict[str, Entry]) -> dict[str, EffectiveRunnerSetting]:
    return dict(
        effective_runner(
            displayed_runner_keys(HOST_REGISTRY),
            runner_aliases(HOST_REGISTRY),
            SettingsSnapshot(4, entries),
            runner_id="runner-1",
            runner_name="held",
        )
    )


@pytest.mark.parametrize(
    ("entries", "selected", "source", "value_from"),
    [
        ({}, "claude_code.binary", "default", "resolved"),
        ({"harness_binary": Entry("legacy")}, "harness_binary", "entry", "resolved"),
        ({"harness_binary": Entry(None, at_default=True)}, "harness_binary", "default", "resolved"),
        (
            {"harness_binary": Entry("legacy"), "claude_code.binary": Entry("new")},
            "claude_code.binary",
            "entry",
            "entry",
        ),
        (
            {"harness_binary": Entry("legacy"), "claude_code.binary": Entry(None, at_default=True)},
            "claude_code.binary",
            "default",
            "resolved",
        ),
    ],
)
def test_alias_selection(entries: dict[str, Entry], selected: str, source: str, value_from: str) -> None:
    setting = _runner(entries)["claude_code.binary"]
    assert (setting.provenance_key, setting.entry, setting.source, setting.value_from) == (
        selected,
        entries.get(selected),
        source,
        value_from,
    )


def test_permission_mode_is_not_an_autonomy_substitute() -> None:
    alias = runner_aliases(HOST_REGISTRY)["harness_permission_mode"]
    assert (alias.replacement, alias.substitutes) == ("harness.autonomy", False)
    setting = _runner({"harness_permission_mode": Entry("bypassPermissions")})["harness.autonomy"]
    assert (setting.entry, setting.provenance_key, setting.source, setting.value_from) == (
        None,
        "harness.autonomy",
        "default",
        "resolved",
    )


def test_identity_and_membership() -> None:
    settings = _runner({"name": Entry(None, at_default=True), "unknown": Entry(1)})
    assert "unknown" not in settings
    assert settings["id"].lifetime == Lifetime.IMMUTABLE
    assert (settings["id"].value_from, settings["id"].identity_value) == ("identity", "runner-1")
    assert (settings["name"].value_from, settings["name"].identity_value) == ("identity", "held")
    name = _runner({"name": Entry("display")})["name"]
    assert (name.value_from, name.entry, name.source) == ("entry", Entry("display"), "entry")


@pytest.mark.parametrize(
    ("entry", "source", "value_from"),
    [
        (Entry(7), "entry", "entry"),
        (Entry(None, at_default=True), "default", "resolved"),
        (None, "default", "resolved"),
    ],
)
def test_a_host_setting_is_stated_or_at_its_default(entry: Entry | None, source: str, value_from: str) -> None:
    entries = {"unknown": Entry(1)} if entry is None else {"unknown": Entry(1), "tick_seconds": entry}

    settings = effective_host({"tick_seconds": Lifetime.PASS}, SettingsSnapshot(1, entries))

    assert list(settings) == ["tick_seconds"]
    setting = settings["tick_seconds"]
    assert (setting.lifetime, setting.entry, setting.source, setting.value_from) == (
        Lifetime.PASS,
        entry,
        source,
        value_from,
    )
