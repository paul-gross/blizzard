"""The live config source resolves the settings reader's current snapshot through the footing on each read."""

from __future__ import annotations

from pathlib import Path

from winter_fleet.foundation.flags import FlagRegistry
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.model import HubSettingsSnapshot
from winter_fleet.hub.settings.reader import HubSettingsReader
from winter_fleet.hub.settings.source import HubConfigSource


class _Settings:
    """A settings store whose revision advances with each committed snapshot."""

    def __init__(self) -> None:
        self.current = HubSettingsSnapshot(revision=0, entries={})

    def commit(self, entries: dict[str, Entry]) -> None:
        self.current = HubSettingsSnapshot(revision=self.current.revision + 1, entries=entries)

    def revision(self) -> int:
        return self.current.revision

    def snapshot(self) -> HubSettingsSnapshot:
        return self.current


def _boot(root: Path) -> HubConfig:
    return HubConfig(root=root, db_url=HubConfig.default_db_url(root))


def test_a_source_over_a_reader_and_footing_resolves_each_read_live(tmp_path: Path) -> None:
    store = _Settings()
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    source = HubConfigSource(_boot(tmp_path), (HubSettingsReader(store), footing))
    store.commit({"runner_offline_after_seconds": Entry(17)})
    assert source.resolved().runner_offline_after_seconds == 17
    assert source.current().runner_offline_after_seconds == 17
    store.commit({"runner_offline_after_seconds": Entry(23)})
    assert source.current().runner_offline_after_seconds == 23


def test_a_boot_only_source_resolves_boot(tmp_path: Path) -> None:
    boot = _boot(tmp_path)
    source = HubConfigSource(boot, None)
    assert source.boot is boot
    assert source.resolved() is boot
    assert source.current() is boot
