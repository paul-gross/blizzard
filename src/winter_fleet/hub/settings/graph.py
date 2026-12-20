"""The hub's settings objects as one graph: the store, its reader and authoring service, and their footing."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.hub.settings.footing import HubSettingsFooting
from winter_fleet.hub.settings.model import IReadHubSettingsAdmin
from winter_fleet.hub.settings.reader import HubSettingsReader
from winter_fleet.hub.settings.service import HubSettingsAuthoring


@dataclass(frozen=True)
class HubSettingsGraph:
    store: IReadHubSettingsAdmin
    reader: HubSettingsReader
    authoring: HubSettingsAuthoring
    footing: HubSettingsFooting
