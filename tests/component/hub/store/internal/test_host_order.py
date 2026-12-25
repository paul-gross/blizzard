"""Tenant-serialized host display order and its projection onto runner lists."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest

from tests.support.migrations.store_backends import MigratedHub
from tests.support.scaffolding import hub_store_connections
from winter_fleet.hub.domain.runners.host import (
    HostAddition,
    HostLifecycleFact,
    HostOrderUnavailable,
    InvalidHostPlacement,
)
from winter_fleet.hub.domain.runners.host_enrollment import HostOrderService
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.registration import RunnerAddition
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.transactions import HubTransactions

_AT = datetime(2026, 12, 25, tzinfo=UTC)


def _add(hosts: HostRegistryStore, key: str) -> None:
    hosts.add(HostAddition(key, key, f"hash-{key}", at=_AT, by="op"))


def test_legacy_order_then_append_and_move_with_runners(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub("head")
    connections = hub_store_connections(engine)
    hosts = HostRegistryStore(connections)
    service = HostOrderService(hosts, HubTransactions(connections))
    runners = RunnerRegistryStore(connections)
    for key in ("b", "a"):
        _add(hosts, key)
    with connections.write("legacy_hosts") as conn:
        conn.execute(connections.update(s.hosts).values(display_position=None))
    _add(hosts, "0")
    assert [h.host_id for h in hosts.list_hosts()] == ["a", "b", "0"]
    for key in ("1", "2", "3", "4"):
        runners.add(RunnerAddition(key, key, f"runner-{key}", at=_AT, by="op"))
    hosts.adopt(HostLifecycleVersion("a", 0), ["2"], expected_runners={"2": 0})
    hosts.adopt(HostLifecycleVersion("b", 0), ["4", "3"], expected_runners={"4": 0, "3": 0})
    assert [r.runner_id for r in runners.list_runners()] == ["2", "3", "4", "1"]
    assert service.move("b", before="a", after=None).host_id == "b"
    service.move("0", before=None, after="b")
    _add(hosts, "00")
    assert [h.host_id for h in HostRegistryStore(connections).list_hosts()] == ["b", "0", "a", "00"]
    assert [r.runner_id for r in runners.list_runners()] == ["3", "4", "2", "1"]


def test_unavailable_participants_leave_order_intact(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub("head")
    connections = hub_store_connections(engine)
    hosts = HostRegistryStore(connections)
    service = HostOrderService(hosts, HubTransactions(connections))
    for key in "abc":
        _add(hosts, key)
    hosts.record_retirement(HostLifecycleVersion("a", 0), fact=HostLifecycleFact("a", True, _AT, "op"), at=_AT, by="op")
    for before, after in (("b", None), (None, "b"), ("a", "c")):
        with pytest.raises(InvalidHostPlacement):
            service.move("b", before=before, after=after)
    for key in ("a", "missing"):
        with pytest.raises(HostOrderUnavailable) as error:
            service.move(key, before=None, after=None)
        assert error.value.host_id == key
        with pytest.raises(HostOrderUnavailable) as error:
            service.move("c", before=key, after=None)
        assert error.value.host_id == key
    assert [h.host_id for h in hosts.list_hosts(include_retired=True)] == list("abc")


def test_simultaneous_moves_preserve_both_edits(migrated_hub: MigratedHub) -> None:
    _, engine = migrated_hub("head")
    connections = hub_store_connections(engine)
    hosts = HostRegistryStore(connections)
    service = HostOrderService(hosts, HubTransactions(connections))
    for key in "abcd":
        _add(hosts, key)
    start = Barrier(2)

    def move(key: str) -> None:
        start.wait(timeout=10)
        service.move(key, before=None, after="a" if key == "c" else None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(move, "cd"))
    assert [h.host_id for h in hosts.list_hosts()] == list("dacb")
