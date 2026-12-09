"""The stand-in host root's host-free graph: the disk route answers absent, not an unbuilt service (unit tier)."""

# exemplar: bzh:dependency-injection — the host-free graph composes the same area registrations as the hosted one, each
# host service owing its absent declaration.

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

import pytest
from fastapi import FastAPI

from blizzard.foundation.registry.interface import Lifetime, Registry, ServiceAbsent, port
from blizzard.foundation.registry.internal.recording import Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import HOST_LIFETIMES, build_container
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import BuiltRunner
from exemplar.runner import host_root
from exemplar.runner.api import disk as disk_api
from exemplar.runner.disk import wiring as disk
from exemplar.runner.disk.reading import HostDiskReader
from tests.support.route_resolution import RouteDependency, route_dependencies, unanswered_host_free_dependencies


def _contexts(registry: RecordingRegistry) -> ScopeValues:
    return ScopeValues(
        tuple(
            supply(port(cast("type[object]", entry.key)), object())
            for entry in registry.entries
            if entry.kind is Kind.CONTEXT and entry.lifetime is Lifetime.PROCESS
        )
    )


@contextmanager
def _host_free(stored: bool) -> Generator[tuple[OwnedChild, OwnedChild]]:
    registry = host_root.host_free_registered(stored=stored)
    process = build_container(registry, HOST_LIFETIMES, owner="guard", values=_contexts(registry))
    child = open_child(
        process,
        lifetime=Lifetime.RUNNER,
        owner="rn_store_less",
        values=ScopeValues((supply(port(BuiltRunner), BuiltRunner("rn_store_less", cast("RunnerConfig", object()))),)),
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


@pytest.mark.parametrize("stored", [False, True])
def test_the_disk_route_resolves_or_refuses_as_absent_on_the_host_free_graph(stored: bool) -> None:
    routes = _disk_routes()
    assert [each.route for each in routes] == ["GET /api/host/disk"]
    with _host_free(stored) as (process, child):
        assert unanswered_host_free_dependencies(routes, process, child) == []


@pytest.mark.parametrize("stored", [False, True])
def test_the_host_free_graph_refuses_the_disk_reader_with_the_disk_areas_label(stored: bool) -> None:
    with _host_free(stored) as (process, _), pytest.raises(ServiceAbsent) as refused:
        process.resolver.get(HostDiskReader)
    assert refused.value.label == disk.DISK_READER_ABSENT


def test_the_host_free_gate_fails_when_the_disk_area_declares_nothing_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disk, "register_absent", _declare_nothing)
    with _host_free(stored=False) as (process, child):
        assert unanswered_host_free_dependencies(_disk_routes(), process, child) == [
            "GET /api/host/disk: HostDiskReader is not absent: NoFactoryError"
        ]
