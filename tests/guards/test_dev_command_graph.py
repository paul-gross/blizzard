"""Each graph ``dev check-invariants`` selects validates and keeps the registration rules (``bzh:dependency-injection``):
the client's ``COMMAND`` areas, the hub half's area and the runner local root's, each against a planted violation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Any

import httpx2
import pytest

from tests.support.container_guards import (
    alias_identity_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    lifetime_violations,
    role_key_violations,
    typed_accessor_violations,
)
from tests.support.recorded_graphs import DEV_CLIENT_AREAS, DEV_GRAPHS, RecordedGraph
from tests.support.worker_http import bind_transport
from winter_fleet.cli import command_root
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import RecordingRegistry
from winter_fleet.foundation.registry.internal.translation import (
    COMMAND_LIFETIMES,
    HOST_LIFETIMES,
    HUB_LIFETIMES,
    ProcessLifetimes,
)
from winter_fleet.foundation.registry.scopes import ScopeValues


class _Missing:
    pass


class _Needs:
    def __init__(self, missing: _Missing) -> None:
        self.missing = missing


def _client_areas(monkeypatch: pytest.MonkeyPatch) -> list[command_root.Area]:
    """The areas the command itself composes when both daemons are named."""
    composed: list[command_root.Area] = []
    scope: Callable[..., AbstractContextManager[dict[str, object]]] = command_root.command_scope

    def recording(areas: Sequence[command_root.Area], **kwargs: Any) -> AbstractContextManager[dict[str, object]]:
        composed.extend(areas)
        return scope(areas, **kwargs)

    monkeypatch.setattr(command_root, "command_scope", recording)
    bound = bind_transport(lambda request: httpx2.Response(200, json={"violations": []}))
    argv = ["dev", "check-invariants", "--hub-url", "http://hub.example", "--runner-url", "http://host.example"]
    result = bound.runner.invoke(blizzard, argv)
    assert result.exit_code == 0, result.output
    return composed


def _graph(name: str) -> RecordedGraph:
    return next(graph for graph in DEV_GRAPHS if graph.name == name)


def _checks(lifetimes: ProcessLifetimes) -> list[Callable[[RecordingRegistry], list[str]]]:
    return [
        lambda registry: graph_builds(registry, lifetimes, ScopeValues()),
        duplicate_owners,
        lambda registry: lifetime_violations(registry, lifetimes),
        alias_identity_violations,
        role_key_violations,
        default_factory_violations,
        typed_accessor_violations,
    ]


def _assert_clean_and_fails_a_plant(
    record: Callable[[], RecordingRegistry], lifetimes: ProcessLifetimes, root: Lifetime
) -> None:
    def problems(registry: RecordingRegistry) -> list[str]:
        return [problem for check in _checks(lifetimes) for problem in check(registry)]

    assert problems(record()) == []
    planted = record()
    planted.service(_Needs, lifetime=root)
    assert problems(planted) != []


def test_the_client_graph_is_valid_on_the_command_lifetime(monkeypatch: pytest.MonkeyPatch) -> None:
    areas = _client_areas(monkeypatch)

    assert tuple(areas) == DEV_CLIENT_AREAS
    _assert_clean_and_fails_a_plant(_graph("dev-client").record, COMMAND_LIFETIMES, Lifetime.COMMAND)


def test_the_offline_hub_graph_is_valid_on_the_hub_translation() -> None:
    _assert_clean_and_fails_a_plant(_graph("dev-offline-hub").record, HUB_LIFETIMES, Lifetime.PROCESS)


def test_the_offline_runner_graph_is_valid_on_the_host_translation() -> None:
    _assert_clean_and_fails_a_plant(_graph("dev-offline-runner").record, HOST_LIFETIMES, Lifetime.PROCESS)
