"""The hub's one live config source: the boot config, the config a pass bound, and the settings' live resolution."""

from __future__ import annotations

from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.pass_config import current_pass_config
from winter_fleet.hub.settings.reader import HubSettingsReader


def resolve_live_config(reader: HubSettingsReader, footing: HubSettingsFooting) -> HubConfig:
    """The config ``footing`` resolves from ``reader``'s current snapshot."""
    return footing.resolve(reader.snapshot().entries)


class HubConfigSource:
    """Where every live reader of the hub's config reads it: ``boot`` alone when the hub holds no settings."""

    def __init__(self, boot: HubConfig, live: tuple[HubSettingsReader, HubSettingsFooting] | None) -> None:
        self._boot = boot
        self._live = live

    @property
    def boot(self) -> HubConfig:
        """The config the process was started with."""
        return self._boot

    def resolved(self) -> HubConfig:
        """The settings' live resolution, or the boot config without settings — what a pass binds."""
        return self._boot if self._live is None else resolve_live_config(*self._live)

    def isolated(self) -> HubConfigSource:
        """A source over the same settings with an independent reader lock."""
        if self._live is None:
            return self
        reader, footing = self._live
        return HubConfigSource(self._boot, (reader.isolated(), footing))

    def current(self) -> HubConfig:
        """The config the running pass bound, else :meth:`resolved`."""
        bound = current_pass_config()
        return bound if bound is not None else self.resolved()
