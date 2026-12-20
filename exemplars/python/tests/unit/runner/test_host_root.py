"""The stand-in host root's host-free graph: the disk route answers absent, not an unbuilt service (unit tier)."""

# exemplar: bzh:dependency-injection — the host-free graph composes the same area registrations as the hosted one, each
# host service owing its absent declaration.

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

import pytest
from fastapi import FastAPI

from exemplar.runner import host_root
from exemplar.runner.api import disk as disk_api
from exemplar.runner.disk import wiring as disk
from exemplar.runner.disk.reading import HostDiskReader
from tests.support.route_resolution import RouteDependency, route_dependencies, unanswered_host_free_dependencies
from winter_fleet.foundation.registry.interface import Lifetime, Registry, ServiceAbsent, port
from winter_fleet.foundation.registry.internal.recording import Kind, RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from winter_fleet.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner


def _contexts(registry: RecordingRegistry) -> ScopeValues:
    return ScopeValues(
        tuple(
            supply(port(cast("type[object]", entry.key)), object())
            for entry in registry.entries
            if entry.kind is Kind.CONTEXT and entry.lifetime is Lifetime.PROCESS
        )
    )


@contextmanager
def _host_free() -> Generator[tuple[OwnedChild, OwnedChild]]:
    registry = host_root.host_free_registered()
    process = build_container(registry, HOST_LIFETIMES, owner="guard", values=_contexts(registry))
    child = open_child(
        process,
        lifetime=Lifetime.RUNNER,
        owner="rn_host_free",
        values=ScopeValues((supply(port(BuiltRunner), BuiltRunner("rn_host_free", cast("RunnerConfig", object()))),)),
    )
    try:
        yield process, child
    finally:
        child.close()
        process.close()


def _declare_nothing(registry: Registry) -> None:
    del registry


def _disk_routes() -> list[RouteDependency]:
    app = FastAPI()
    app.include_router(disk_api.router)
    return route_dependencies(app)


def test_the_disk_route_resolves_or_refuses_as_absent_on_the_host_free_graph() -> None:
    routes = _disk_routes()
    assert [each.route for each in routes] == ["GET /api/host/disk"]
    with _host_free() as (process, child):
        assert unanswered_host_free_dependencies(routes, process, child) == []


def test_the_host_free_graph_refuses_the_disk_reader_with_the_disk_areas_label() -> None:
    with _host_free() as (process, _), pytest.raises(ServiceAbsent) as refused:
        process.resolver.get(HostDiskReader)
    assert refused.value.label == disk.DISK_READER_ABSENT


def test_the_host_free_gate_fails_when_the_disk_area_declares_nothing_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disk, "register_absent", _declare_nothing)
    with _host_free() as (process, child):
        assert unanswered_host_free_dependencies(_disk_routes(), process, child) == [
            "GET /api/host/disk: HostDiskReader is not absent: NoFactoryError"
        ]
