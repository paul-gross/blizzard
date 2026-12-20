"""Two tenants on one hub, at the store (component tier): every scoped adapter keeps each tenant's rows its own.

Both tenants are seeded alike through the API (every record kind a tenant route names), so each tenant-owned table
holds rows of both. Then every row a tenant wrote carries that tenant's id, and every adapter a tenant's stores are
built from reads back none of the other tenant's records.
"""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import build_hub, hub_scoped, scoped_connections, second_core
from tests.support.tenant_isolation_world import Two, seeded
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import OWNING
from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.hub.process_root import registered
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.internal.cadence_store import CadenceStore
from winter_fleet.hub.tenancy import StoreScope


@pytest.fixture
def two(tmp_path: Path) -> Two:
    hub = build_hub(tmp_path, auth_mode="oauth")
    return Two(hub, *seeded(hub, "alpha", "beta"))


#: The reads an adapter offers with no argument: every listing a tenant's stores answer whole.
_READ_PREFIXES = ("list", "load", "count", "all", "live", "pending", "read", "latest", "enabled", "known")


def _tenant_owned() -> list[sa.Table]:
    return [table for table in schema.metadata.sorted_tables if table.name not in schema.GLOBAL_TABLES]


def _text_of(row: sa.Row[Any]) -> str:
    return " ".join(str(value) for value in row if isinstance(value, str))


def test_every_row_a_tenant_wrote_carries_that_tenant(two: Two) -> None:
    written: dict[str, set[str]] = {}
    with two.hub.engine.connect() as conn:
        for table in _tenant_owned():
            for row in conn.execute(hub_scoped(sa.select(table))):
                text = _text_of(row)
                for t in two.both():
                    if any(marker in text for marker in t.markers if len(marker) > 6):
                        written.setdefault(table.name, set()).add(t.label)
                        assert row.tenant_id == t.harness.tenant, f"{table.name} holds {t.label}'s row elsewhere"
    both = sorted(name for name, labels in written.items() if labels == {"alpha", "beta"})
    assert len(both) >= 15, both


def _reads_of(adapter: object) -> Iterator[tuple[str, object]]:
    """Each argument-free read ``adapter`` offers, called."""
    for name, method in inspect.getmembers(adapter, inspect.ismethod):
        if name.startswith("_") or not name.startswith(_READ_PREFIXES):
            continue
        parameters = inspect.signature(method).parameters.values()
        if any(p.default is inspect.Parameter.empty and p.kind is not p.VAR_KEYWORD for p in parameters):
            continue
        yield name, method()


#: Where every adapter over the hub's tables is built.
_STORE_PACKAGE = "winter_fleet.hub.store"


def _store_adapter_keys() -> list[tuple[str, type[Any]]]:
    """Each tenant-lifetime registration the hub graph records whose builder lives in the store package, by name."""
    keys = [
        (entry.key.__qualname__, entry.key)
        for entry in registered(store_backed=True).entries
        if entry.lifetime is Lifetime.TENANT
        and entry.kind in OWNING
        and isinstance(entry.key, type)
        and getattr(entry.source, "__module__", "").startswith(f"{_STORE_PACKAGE}.")
    ]
    assert keys, "the hub graph records no tenant-lifetime store registration"
    return keys


def _adapters(tenant: Resolver) -> Iterator[tuple[str, object]]:
    for name, adapter_type in _store_adapter_keys():
        value = tenant.get(adapter_type)
        yield name, value
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            for inner in dataclasses.fields(value):
                yield f"{name}.{inner.name}", getattr(value, inner.name)


def test_each_tenants_adapters_read_back_none_of_the_others_records(two: Two) -> None:
    process = second_core(two.hub)
    called: set[str] = set()
    for reader, other in ((two.first, two.second), (two.second, two.first)):
        tenant = process.tenants.open(StoreScope(reader.harness.tenant)).resolver
        for adapter_name, adapter in _adapters(tenant):
            for read, answer in _reads_of(adapter):
                text = repr(answer)
                called.add(f"{adapter_name}.{read}")
                leaked = {marker for marker in other.markers if len(marker) > 6 and marker in text}
                assert not leaked, f"{reader.label}'s {adapter_name}.{read} reads {other.label}'s {sorted(leaked)}"
    assert len(called) >= 15, sorted(called)


def test_each_tenants_cadence_store_reads_back_none_of_the_others_cadences(two: Two) -> None:
    for reader, other in ((two.first, two.second), (two.second, two.first)):
        store = CadenceStore(scoped_connections(two.hub.engine, reader.harness.tenant))
        own = store.list_all()
        assert [cadence.cadence_id for cadence in own] == [reader.ids["cadence_id"]]
        assert store.get(other.ids["cadence_id"]) is None
        text = repr(own)
        assert not {marker for marker in other.markers if len(marker) > 6 and marker in text}
