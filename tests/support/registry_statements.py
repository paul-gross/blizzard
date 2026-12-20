"""A store-backed work-source registry over a hub harness, and the statements its reads issue."""

from __future__ import annotations

import re
from collections.abc import Callable

from tests.support.scaffolding import HubHarness, capture_statements, hub_store_connections
from winter_fleet.hub.domain.config.revisions import IReadConfigRevisions
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, IReadWorkSourceRepository
from winter_fleet.hub.live_config import ConfigObjectCache
from winter_fleet.hub.store.internal.config_revisions_store import ConfigRevisionsStore
from winter_fleet.hub.work_sources.internal.hub_work_source import HubWorkSource
from winter_fleet.hub.work_sources.registry import BuiltWorkSource, StoreWorkSourceRegistry

_REGISTRY_TABLES = re.compile(r"\b(?:FROM|JOIN)\s+(?:work_sources|work_source_lifecycle_facts)\b")


def registry_over(
    records: IReadWorkSourceRepository,
    revisions: IReadConfigRevisions,
    built_in: object,
    build: Callable[[ConfiguredWorkSource], BuiltWorkSource],
    *,
    close_forge_writes_enabled: bool = True,
) -> StoreWorkSourceRegistry:
    """The production registry over ``records`` and ``revisions``, building through ``build`` with a cache of its
    own."""
    assert isinstance(built_in, HubWorkSource)
    return StoreWorkSourceRegistry(
        records=records,
        objects=ConfigObjectCache(revisions),
        build=build,
        built_in=built_in,
        close_forge_writes_enabled=close_forge_writes_enabled,
    )


def stored_registry(
    hub: HubHarness, build: Callable[[ConfiguredWorkSource], BuiltWorkSource]
) -> StoreWorkSourceRegistry:
    """:func:`registry_over` ``hub``'s own records — the harness's ``work_sources`` fake issues no statements."""
    return registry_over(
        hub.default_adapter(IReadWorkSourceRepository),
        ConfigRevisionsStore(hub_store_connections(hub.engine)),
        hub.work_sources.get("hub"),
        build,
    )


def registry_statements(hub: HubHarness, fn: Callable[[], object]) -> int:
    """How many of ``fn``'s statements read the config revisions or work-source records."""
    with capture_statements(hub.engine) as statements:
        fn()
    return sum(_REGISTRY_TABLES.search(statement) is not None for statement, _ in statements)
