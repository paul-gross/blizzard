"""Every hub verb's command graph validates and keeps its registration rules (``bzh:dependency-injection``).

The walk covers the whole ``hub`` tree. Each rule gate runs over the real registration ``hub status`` builds from and
over that registration with a planted violation."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence

import click
import pytest

from blizzard.cli import command_root
from blizzard.foundation.registry.interface import Lifetime, port
from blizzard.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry
from blizzard.foundation.registry.internal.translation import COMMAND_LIFETIMES, HUB_LIFETIMES
from blizzard.foundation.registry.legacy import LegacyRegistry
from blizzard.foundation.registry.scopes import Resolver, ScopeValues
from blizzard.hub import process_root
from blizzard.hub.cli import hub
from blizzard.hub.cli.command import HubCommand
from blizzard.hub.cli.context import CliContext
from blizzard.hub.cli.local_command import LocalCommand, StoreMoveCommand
from blizzard.hub.cli.local_root import StoreBacked, event_log_graph
from blizzard.hub.cli.local_services import ForgePreflight
from blizzard.hub.cli.status import status
from blizzard.hub.store.errors import HubStoreConnections
from tests.support.container_guards import (
    alias_identity_violations,
    default_factory_violations,
    duplicate_owners,
    graph_builds,
    legacy_registrations,
    lifetime_violations,
    role_key_violations,
    typed_accessor_violations,
)

type Check = Callable[[RecordingRegistry], list[str]]


def _builds(registry: RecordingRegistry) -> list[str]:
    return graph_builds(registry, COMMAND_LIFETIMES, ScopeValues())


def _lifetimes(registry: RecordingRegistry) -> list[str]:
    return lifetime_violations(registry, COMMAND_LIFETIMES)


class _IRole:
    pass


class _Missing(_IRole):
    pass


class _Needs:
    def __init__(self, missing: _Missing) -> None:
        self.missing = missing


class _Defaulted:
    def __init__(self, limit: int = 3) -> None:
        self.limit = limit


class _TakesResolver:
    def __init__(self, resolver: Resolver) -> None:
        self.resolver = resolver


class _LegacyState:
    pass


def _legacy_state() -> _LegacyState:
    return _LegacyState()


def _second_context(cli: CliContext) -> CliContext:
    return cli


def _plant_missing(registry: RecordingRegistry) -> None:
    registry.service(_Needs, lifetime=Lifetime.COMMAND)


def _plant_second_owner(registry: RecordingRegistry) -> None:
    registry.factory(_second_context, lifetime=Lifetime.COMMAND)


def _plant_other_lifetime(registry: RecordingRegistry) -> None:
    registry.service(_Missing, lifetime=Lifetime.REQUEST)


def _plant_alias_over_two_owners(registry: RecordingRegistry) -> None:
    first = registry.service(_Missing, lifetime=Lifetime.COMMAND)
    registry.service(_Missing, lifetime=Lifetime.COMMAND)
    registry.alias(port(_IRole), first)


def _plant_role_clash(registry: RecordingRegistry) -> None:
    owned = registry.service(_Missing, lifetime=Lifetime.COMMAND)
    registry.alias(port(_IRole), owned)
    registry.alias(port(_IRole), owned)


def _plant_default(registry: RecordingRegistry) -> None:
    registry.service(_Defaulted, lifetime=Lifetime.COMMAND)


def _plant_resolver(registry: RecordingRegistry) -> None:
    registry.service(_TakesResolver, lifetime=Lifetime.COMMAND)


_CHECKS: list[tuple[Check, Callable[[RecordingRegistry], None]]] = [
    (_builds, _plant_missing),
    (duplicate_owners, _plant_second_owner),
    (_lifetimes, _plant_other_lifetime),
    (alias_identity_violations, _plant_alias_over_two_owners),
    (role_key_violations, _plant_role_clash),
    (default_factory_violations, _plant_default),
    (typed_accessor_violations, _plant_resolver),
]


def _status() -> HubCommand:
    assert isinstance(status, HubCommand)
    return status


def _graph() -> RecordingRegistry:
    return command_root.registered(_status().areas())


@pytest.mark.parametrize(("check", "plant"), _CHECKS)
def test_the_status_graph_passes_each_check_and_fails_its_planted_violation(
    check: Check, plant: Callable[[RecordingRegistry], None]
) -> None:
    assert check(_graph()) == []
    planted = _graph()
    plant(planted)
    assert check(planted) != []


def test_the_status_graph_declares_no_legacy_registration() -> None:
    assert legacy_registrations(_graph()) == []
    planted = LegacyRegistry()
    for register in _status().areas():
        register(planted)
    planted.leaf(_legacy_state, lifetime=Lifetime.COMMAND)
    assert legacy_registrations(planted) == ["_LegacyState is a legacy leaf"]


#: The one hub verb that builds no command container: it starts the hosted hub, whose root the app owns.
_HOSTED_START = "host"


def _walk(group: click.Group, prefix: str = "") -> Iterator[tuple[str, click.Command]]:
    context = click.Context(group)
    for name in group.list_commands(context):
        command = group.get_command(context, name)
        assert command is not None
        path = f"{prefix}{name}"
        if isinstance(command, click.Group):
            yield from _walk(command, f"{path} ")
        else:
            yield path, command


def _outside_the_root(commands: Iterable[tuple[str, click.Command]]) -> list[str]:
    classes = (HubCommand, LocalCommand, StoreMoveCommand)
    return sorted(path for path, command in commands if not isinstance(command, classes) and path != _HOSTED_START)


def _client_verbs() -> list[tuple[str, HubCommand]]:
    return [(path, command) for path, command in _walk(hub) if isinstance(command, HubCommand)]


def test_every_hub_command_is_a_client_verb_a_local_verb_or_the_hosted_start() -> None:
    commands = list(_walk(hub))

    assert _outside_the_root(commands) == []
    assert _HOSTED_START in {path for path, _ in commands}
    assert _outside_the_root([*commands, ("chunk planted", click.Command("planted"))]) == ["chunk planted"]


def _local_graphs() -> dict[str, tuple[RecordingRegistry, list[type[object]]]]:
    """Each local verb's selected graph and the types its root resolves; ``init`` and ``migrate`` select the one the
    event log opener declares."""
    graphs: dict[str, tuple[RecordingRegistry, list[type[object]]]] = {}
    for path, command in _walk(hub):
        if isinstance(command, StoreMoveCommand):
            graph, collaborators = event_log_graph()
            areas: Sequence[command_root.Area] = ()
        elif isinstance(command, LocalCommand):
            graph, collaborators, areas = command.graph(), command.collaborators(), command.areas()
        else:
            continue
        store_backed = isinstance(graph, StoreBacked)
        registry = process_root.registered(store_backed=True) if store_backed else RecordingRegistry()
        for area in areas:
            area(registry)
        graphs[path] = (registry, list(collaborators.values()))
    return graphs


_LOCAL_CHECKS: list[Check] = [
    lambda registry: graph_builds(registry, HUB_LIFETIMES, ScopeValues()),
    duplicate_owners,
    lambda registry: lifetime_violations(registry, HUB_LIFETIMES),
    alias_identity_violations,
    role_key_violations,
    default_factory_violations,
    typed_accessor_violations,
]


def test_every_local_verb_selects_a_graph_that_builds_and_registers_what_it_declares() -> None:
    graphs = _local_graphs()

    assert set(graphs) == {"init", "migrate", "config import-legacy", "config check-forges", "secret rotate-key"}
    assert {
        path: problems
        for path, (registry, _) in graphs.items()
        if (problems := [problem for check in _LOCAL_CHECKS for problem in check(registry)])
    } == {}
    assert {
        path: missing for path, (registry, wanted) in graphs.items() if (missing := _unregistered(registry, wanted))
    } == {}


def test_check_forges_opens_no_hub_graph_and_a_local_graph_fails_a_planted_violation() -> None:
    forges, _ = _local_graphs()["config check-forges"]
    rotation, _ = _local_graphs()["secret rotate-key"]

    assert {entry.key for entry in forges.entries} == {HubStoreConnections, ForgePreflight}
    rotation.service(_TakesResolver, lifetime=Lifetime.PROCESS)
    assert typed_accessor_violations(rotation) != []
    forges.service(_Needs, lifetime=Lifetime.PROCESS)
    assert _LOCAL_CHECKS[0](forges) != []


def _unregistered(registry: RecordingRegistry, collaborators: Iterable[type[object]]) -> list[type[object]]:
    keys = {entry.key for entry in registry.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS}
    return [wanted for wanted in collaborators if wanted not in keys]


def test_every_client_verb_builds_its_graph_and_registers_what_it_declares() -> None:
    verbs = _client_verbs()
    graphs = {tuple(command.areas()): command_root.registered(command.areas()) for _, command in verbs}

    assert verbs
    for graph in graphs.values():
        assert _builds(graph) == []
        assert _lifetimes(graph) == []
    assert {
        path: missing
        for path, command in verbs
        if (missing := _unregistered(graphs[tuple(command.areas())], command.collaborators.values()))
    } == {}


def test_an_unregistered_collaborator_is_reported() -> None:
    declared: list[type[object]] = [*_status().collaborators.values(), _Missing]

    assert _unregistered(_graph(), declared) == [_Missing]
