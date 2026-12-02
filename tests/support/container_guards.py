"""Guard helpers for registered graphs and registry import boundaries.

Each helper returns the problems it finds, empty when none, so a caller asserts on the whole list and a planted case can
prove the helper fails what it should. The graph helpers take a ``RecordingRegistry``; the boundary helpers scan source."""

from __future__ import annotations

import ast
import inspect
import sys
import textwrap
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import cache
from pathlib import Path
from typing import cast, get_args, get_origin

from blizzard.foundation.registry.interface import Lifetime
from blizzard.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry, Registration
from blizzard.foundation.registry.internal.translation import (
    GraphRefused,
    ProcessLifetimes,
    build_container,
)
from blizzard.foundation.registry.scopes import OwnedChild, Resolver, ScopeValues
from blizzard.hub.process_root import HubProcess
from blizzard.hub.scopes.tenants import TenantContainers
from blizzard.runner.composition import HostProcess, RunnerProcess
from blizzard.runner.store.scoped import RunnerStoreConnections
from blizzard.runner.stores import HostReadStores, HostStores, RunnerStores

_INTERFACE = "blizzard.foundation.registry.interface"
_REGISTRY_PACKAGE = ("foundation", "registry")
#: The hub's and the runner host's route edges, and the one dishka module each may import.
_ROUTE_EDGES = (("hub", "api"), ("runner", "api"))
#: The runner app module, a route edge outside ``runner/api/``.
_ROUTE_EDGE_MODULES = (("runner", "app.py"),)
_ROUTE_EDGE_DISHKA = "dishka.integrations.fastapi"

#: The CLI's command roots, relative to the source root; they compose areas and register nothing themselves.
CLI_ROOTS: tuple[Path, ...] = (
    Path("cli/command_root.py"),
    Path("cli/dev.py"),
    Path("hub/cli/command.py"),
    Path("hub/cli/local_command.py"),
    Path("hub/cli/local_root.py"),
    Path("hub/cli/invariants.py"),
    Path("runner/cli/local_root.py"),
    Path("runner/cli/host_command_root.py"),
    Path("runner/cli/store_file_roots.py"),
    Path("runner/cli/container_command.py"),
    Path("runner/cli/daemon_command.py"),
    Path("runner/cli/local_command.py"),
    Path("runner/cli/command_base.py"),
)

#: The hub's, the CLI's and the runner host's roots, relative to the source root, which the wiring boundary exempts.
PROCESS_ROOTS: frozenset[Path] = frozenset(
    {
        Path("hub/process_root.py"),
        Path("hub/app.py"),
        Path("runner/composition.py"),
        Path("runner/edge_wiring.py"),
        Path("runner/host_root.py"),
        Path("runner/app.py"),
        *CLI_ROOTS,
    }
)

#: The hub's roots, relative to the source root: they compose areas and orchestrate lifecycles, and register nothing
#: themselves.
HUB_ROOTS: tuple[Path, ...] = (Path("hub/process_root.py"), Path("hub/app.py"), Path("hub/composition.py"))

#: The ``Registry`` verbs that declare a registration.
REGISTRATION_VERBS = frozenset({"service", "factory", "resource", "context", "alias", "absent", "optional"})

#: The names that reach a hub services bag: the tenant and hub-level bags, the stores and core they were built from,
#: the request bridge's dependencies, and the chunk read bundle. No module under ``src/blizzard`` names one.
BAG_NAMES = frozenset(
    {
        "TenantServices",
        "HubServices",
        "TenantStores",
        "HubCore",
        "TenantCache",
        "ServedTenant",
        "TenantServing",
        "IOpenTenantServices",
        "TenantServicesOpener",
        "TenantServiceParts",
        "Services",
        "Hub",
        "hub_services",
        "tenant_services",
        "ChunkReadStores",
    }
)

#: The generic resolvers and process handles a registered provider never takes: each reaches every service behind it.
#: A provider names the types it uses.
RESOLVER_TYPES: frozenset[type] = frozenset({Resolver, HubProcess, TenantContainers, OwnedChild})

#: The registration kinds whose source the container calls with resolved parameters.
_CONSTRUCTED = (Kind.SERVICE, Kind.FACTORY, Kind.RESOURCE)


def graph_builds(registry: RecordingRegistry, lifetimes: ProcessLifetimes, values: ScopeValues) -> list[str]:
    """The reason the registered graph does not build under strict validation, if it does not."""
    try:
        build_container(registry, lifetimes, owner="guard", values=values).close()
    except GraphRefused as refused:
        return [str(refused)]
    return []


def duplicate_owners(registry: RecordingRegistry) -> list[str]:
    """Keys more than one registration owns."""
    owners = Counter(entry.key for entry in registry.entries if entry.kind in OWNING)
    return [f"{_name(key)} has {count} owners" for key, count in owners.items() if count > 1]


def lifetime_violations(registry: RecordingRegistry, lifetimes: ProcessLifetimes) -> list[str]:
    """Registrations at a lifetime the process does not use."""
    return [
        f"{_name(entry.key)} is registered at {entry.lifetime.value}, not on {[life.value for life in lifetimes.path]}"
        for entry in registry.entries
        if entry.lifetime is not None and entry.lifetime not in lifetimes.path
    ]


def alias_identity_violations(registry: RecordingRegistry) -> list[str]:
    """Aliases that do not resolve to exactly one owned registration."""
    owned = Counter(entry.key for entry in registry.entries if entry.kind in OWNING)
    return [
        f"alias {_name(entry.key)} targets {_name(entry.target_key)}, which has {owned[entry.target_key]} owners"
        for entry in registry.entries
        if entry.kind is Kind.ALIAS and owned[entry.target_key] != 1
    ]


def role_key_violations(registry: RecordingRegistry) -> list[str]:
    """A role key (an alias or owned key) registered twice, so two roles would share one constructor annotation."""
    keys = Counter(entry.key for entry in registry.entries if entry.kind in OWNING or entry.kind is Kind.ALIAS)
    return [f"{_name(key)} is the key of {count} registrations" for key, count in keys.items() if count > 1]


def default_factory_violations(registry: RecordingRegistry) -> list[str]:
    """Services and factories whose parameters carry a default, which only an explicit factory may pass."""
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in (Kind.SERVICE, Kind.FACTORY, Kind.RESOURCE):
            continue
        problems.extend(_defaulted(entry))
    return problems


def _defaulted(entry: Registration) -> Iterable[str]:
    for name, parameter in inspect.signature(entry.source).parameters.items():
        if parameter.default is not inspect.Parameter.empty:
            yield f"{_name(entry.key)} parameter {name!r} has a default"


def dishka_importers(source_root: Path) -> list[str]:
    """Modules under ``source_root`` that import dishka from outside ``foundation/registry/internal/``; a route edge
    module under ``hub/api/`` or ``runner/api/``, or the runner app module (``src/blizzard/runner/app.py``), may import
    ``dishka.integrations.fastapi`` and nothing else of dishka."""
    problems: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root).parts
        if relative[:3] == (*_REGISTRY_PACKAGE, "internal"):
            continue
        edge = relative[:2] in _ROUTE_EDGES or relative in _ROUTE_EDGE_MODULES
        if any(_is_dishka(name) and not (edge and _is_route_edge_dishka(name)) for name in _imports(path)):
            problems.append(str(path.relative_to(source_root)))
    return problems


def _is_dishka(name: str) -> bool:
    return name == "dishka" or name.startswith("dishka.")


def _is_route_edge_dishka(name: str) -> bool:
    return name == _ROUTE_EDGE_DISHKA or name.startswith(f"{_ROUTE_EDGE_DISHKA}.")


def child_open_violations(root: Path, *, exempt: tuple[tuple[str, ...], ...] = (_REGISTRY_PACKAGE,)) -> list[str]:
    """Modules under ``root`` that call ``.open_child(...)`` directly, outside the exempt package paths.

    ``open_child`` the function is the one door to a child scope; the owner's method of the same name is private to
    ``foundation/registry/`` and the tests of that owner."""
    problems: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if any(relative.parts[: len(prefix)] == prefix for prefix in exempt):
            continue
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open_child":
                problems.append(f"{relative}:{node.lineno}")
    return problems


#: What a domain area's wiring may import beyond the domain itself: the foundation and the tenancy vocabulary.
_DOMAIN_WIRING_REACH = ("blizzard.hub.domain.", "blizzard.foundation.", "blizzard.hub.tenancy")


def wiring_boundary_violations(source_root: Path, *, roots: frozenset[Path] = PROCESS_ROOTS) -> list[str]:
    """Wiring modules (those importing the registry interface) that reach another area's wiring or an adapter; domain
    wiring reaching beyond the domain, the foundation and the tenancy vocabulary; and runner area wiring, a module named
    ``wiring`` or ``*_wiring``, reaching beyond the registry interface and its own package, except the process command
    wiring's clock role. An adapter package's own wiring may import its ``internal/``; the process ``roots`` are
    exempt."""
    problems: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root)
        if relative.parts[:2] == _REGISTRY_PACKAGE or relative in roots:
            continue
        imports = _imports(path)
        if _INTERFACE not in imports:
            continue
        own_area = _module(relative).rpartition(".")[0]
        reported: set[str] = set()
        for name in sorted(imports):
            if not name.startswith("blizzard."):
                continue
            parts = name.split(".")
            if "internal" in parts:
                adapter = ".".join(parts[: parts.index("internal") + 2])
                if _is_wiring(_module(relative)) and ".".join(parts[: parts.index("internal")]) == own_area:
                    continue
                if adapter not in reported:
                    reported.add(adapter)
                    problems.append(f"{relative}: imports the adapter {adapter}")
            elif _is_wiring(name) and name.rpartition(".")[0] != own_area:
                problems.append(f"{relative}: imports another area's wiring {name}")
            elif (
                relative.parts[:2] == ("hub", "domain")
                and not name.startswith(_DOMAIN_WIRING_REACH)
                and name.rpartition(".")[0] not in imports
            ):
                problems.append(f"{relative}: imports {name} from outside the domain")
            elif (
                relative.parts[0] == "runner"
                and _is_area_wiring(_module(relative))
                and not (
                    relative == Path("runner/wiring.py")
                    and name
                    in {
                        "blizzard.foundation.clock",
                        "blizzard.foundation.flags",
                        "blizzard.foundation.logging",
                        "blizzard.foundation.roles",
                        "blizzard.foundation.trace_export.settings",
                    }
                )
                and not (
                    relative == Path("runner/store/wiring.py")
                    and name
                    in {
                        "blizzard.foundation.clock",
                        "blizzard.foundation.roles",
                        "blizzard.runner.process.probe",
                        "blizzard.runner.stores",
                    }
                )
                and not (
                    relative == Path("runner/harness/wiring.py")
                    and name
                    in {
                        "blizzard.foundation.clock",
                        "blizzard.foundation.config_keys",
                        "blizzard.foundation.roles",
                        "blizzard.runner.config_table",
                        "blizzard.runner.process.child_env",
                        "blizzard.runner.process.child_processes",
                        "blizzard.runner.process.probe",
                    }
                )
                and name != _INTERFACE
                and not (relative == Path("runner/process/wiring.py") and name == "blizzard.foundation.clock")
                and name != own_area
                and not name.startswith(f"{own_area}.")
                and name.rpartition(".")[0] not in imports
            ):
                problems.append(f"{relative}: imports {name} from outside its own package")
    return problems


def bag_violations(source_root: Path) -> list[str]:
    """Each place a module under ``source_root`` names a services bag — an import, a definition, a name, or an
    attribute."""
    problems: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            named: str | None = None
            if isinstance(node, ast.alias):
                named = node.name.rpartition(".")[2]
            elif isinstance(node, ast.Name):
                named = node.id
            elif isinstance(node, ast.Attribute):
                named = node.attr
            elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                named = node.name
            if named in BAG_NAMES:
                problems.append(f"{relative}:{getattr(node, 'lineno', 0)}: names {named}")
    return sorted(problems)


def root_registration_violations(source_root: Path, roots: Iterable[Path] = HUB_ROOTS) -> list[str]:
    """Each call of a registration verb in one of ``roots``: a root composes areas, whose wiring registers."""
    problems: list[str] = []
    for relative in roots:
        for node in ast.walk(ast.parse((source_root / relative).read_text(), filename=str(relative))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in REGISTRATION_VERBS
            ):
                problems.append(f"{relative}:{node.lineno}: calls .{node.func.attr}(...)")
    return sorted(problems)


def unbound_connection_takers(registry: RecordingRegistry) -> list[str]:
    """Runner-lifetime providers taking the host's unbound ``RunnerStoreConnections``: an adapter built so reads as an
    empty store and refuses every write."""
    return [
        f"{_name(entry.key)} parameter {name!r} takes the unbound RunnerStoreConnections"
        for entry in registry.entries
        if entry.kind in _CONSTRUCTED and entry.lifetime is Lifetime.RUNNER
        for name, parameter in inspect.signature(entry.source, eval_str=True).parameters.items()
        if RunnerStoreConnections in _types_in(parameter.annotation)
    ]


def typed_accessor_violations(registry: RecordingRegistry) -> list[str]:
    """Each registered provider or service parameter that takes a generic resolver or process handle, however it is
    wrapped (``X | None``, a ``Callable``'s arguments, a generic's parameters)."""
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in _CONSTRUCTED:
            continue
        for name, parameter in inspect.signature(entry.source, eval_str=True).parameters.items():
            reached = sorted(_name(each) for each in _types_in(parameter.annotation) if each in RESOLVER_TYPES)
            problems.extend(f"{_name(entry.source)} parameter {name!r} takes {each}" for each in reached)
    return problems


def _types_in(annotation: object) -> Iterable[type]:
    if isinstance(annotation, (list, tuple)):
        for each in cast("Iterable[object]", annotation):
            yield from _types_in(each)
        return
    if isinstance(annotation, type):
        yield annotation
    for argument in get_args(annotation):
        yield from _types_in(argument)


def _is_wiring(module: str) -> bool:
    return module.rpartition(".")[2] == "wiring"


def _is_area_wiring(module: str) -> bool:
    return _is_wiring(module) or module.rpartition(".")[2].endswith("_wiring")


def _module(relative: Path) -> str:
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(["blizzard", *parts])


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _name(key: object) -> str:
    return getattr(key, "__qualname__", repr(key))


#: The store bundles: adapter-internal aggregations no registered provider takes, except the loop driver's.
STORE_BUNDLES: frozenset[type] = frozenset({RunnerStores, HostStores, HostReadStores})

#: The lifecycle owners: each orchestrates a scope's lifecycle and is never a provider's parameter.
LIFECYCLE_OWNERS: frozenset[type] = frozenset({HostProcess, RunnerProcess})

#: The names of the retired service bags and locators: no class of these names remains, so a parameter type named one
#: is a reintroduction.
RETIRED_LOCATOR_NAMES = frozenset(
    {
        "TenantServices",
        "HubServices",
        "TenantStores",
        "HubCore",
        "TenantCache",
        "ServedTenant",
        "TenantServing",
        "TenantServiceParts",
        "Services",
        "Hub",
        "ChunkReadStores",
        "RunnerWiring",
        "HostedServices",
    }
)

#: The loop driver's providers: they assemble the typed driver state ``LoopContext``, so they alone take its bundles.
LOOP_DRIVER_PROVIDERS: frozenset[str] = frozenset({"blizzard.runner.loop_wiring.loop_context_factory"})


class EndState(Enum):
    """The spec end-state class a non-key parameter type holds."""

    LIFECYCLE_OWNER = "lifecycle owner"
    TYPED_DRIVER_CONTEXT = "typed driver context"
    BORROWED_VALUE = "borrowed value"
    PLAIN_RECORD = "plain record"
    REQUEST_VALUE = "request value"
    BOUNDED_STORE_CAPABILITY = "bounded store capability"


#: The parameter types classified by their end-state class rather than by registration: a type a registered provider
#: or route handler takes that is no registered or context key, and each store bundle — the runner's and the host's are
#: the typed driver state the loop driver's providers assemble ``LoopContext`` from, the host's read bundle the value
#: the host-free app's opener lends its graph.
PARAMETER_CLASSES: Mapping[object, EndState] = {
    RunnerStores: EndState.TYPED_DRIVER_CONTEXT,
    HostStores: EndState.TYPED_DRIVER_CONTEXT,
    HostReadStores: EndState.BORROWED_VALUE,
}


def bag_signature_violations(registry: RecordingRegistry) -> list[str]:
    """Each registered constructor, factory or resource parameter typed by a retired bag or locator, a generic resolver
    or process handle, a lifecycle owner, or a store bundle its :data:`PARAMETER_CLASSES` class does not admit there:
    a typed driver context in the loop driver's providers, a borrowed value where the graph's opener hands it."""
    contexts = {entry.key for entry in registry.entries if entry.kind is Kind.CONTEXT}
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in _CONSTRUCTED:
            continue
        driver = _qualified(entry.source) in LOOP_DRIVER_PROVIDERS
        for name, parameter in inspect.signature(entry.source, eval_str=True).parameters.items():
            admitted = {
                bundle
                for bundle in STORE_BUNDLES
                if (driver and PARAMETER_CLASSES.get(bundle) is EndState.TYPED_DRIVER_CONTEXT)
                or (parameter.annotation in contexts and PARAMETER_CLASSES.get(bundle) is EndState.BORROWED_VALUE)
            }
            problems.extend(
                f"{_name(entry.source)} parameter {name!r} takes {_name(each)}"
                for each in _bags_in(parameter.annotation, admitted=admitted)
            )
    return problems


def bag_dependency_violations(dependencies: Iterable[tuple[str, object]]) -> list[str]:
    """Each route handler's container dependency, by its route, typed by a bag :func:`bag_signature_violations`
    refuses; a route admits no store bundle."""
    return [
        f"{route} takes {_name(each)}"
        for route, dependency in dependencies
        for each in _bags_in(dependency, admitted=frozenset())
    ]


def _bags_in(annotation: object, *, admitted: Iterable[type]) -> list[type]:
    allowed = set(admitted)
    return sorted(
        (
            each
            for each in _types_in(annotation)
            if each.__name__ in RETIRED_LOCATOR_NAMES
            or each in RESOLVER_TYPES
            or each in LIFECYCLE_OWNERS
            or (each in STORE_BUNDLES and each not in allowed)
        ),
        key=_name,
    )


def unclassified_parameters(registry: RecordingRegistry, extra: Iterable[tuple[str, object]] = ()) -> list[str]:
    """Each registered constructor, factory or resource parameter — and each of ``extra``'s (where, type) pairs, a
    route handler's container dependencies — whose type is neither a key ``registry`` registers (owned, aliased,
    optional, absent or context) nor classified in :data:`PARAMETER_CLASSES`."""
    keys = {entry.key for entry in registry.entries}
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in _CONSTRUCTED:
            continue
        for name, parameter in inspect.signature(entry.source, eval_str=True).parameters.items():
            if parameter.annotation not in keys and parameter.annotation not in PARAMETER_CLASSES:
                problems.append(f"{_name(entry.source)} parameter {name!r} takes unclassified {parameter.annotation!r}")
    problems.extend(
        f"{where} takes unclassified {annotation!r}"
        for where, annotation in extra
        if annotation not in keys and annotation not in PARAMETER_CLASSES
    )
    return problems


#: The concrete adapter packages: a class defined under an ``internal`` package, or in the runner's store adapter.
def _is_adapter(cls: type) -> bool:
    parts = cls.__module__.split(".")
    return "internal" in parts or cls.__module__.startswith("blizzard.runner.store.")


def adapter_instance_violations(registry: RecordingRegistry) -> list[str]:
    """Each concrete adapter class more than one owned registration builds in one graph, so two of its ports would be
    two instances."""
    built = Counter(
        cls for entry in registry.entries if entry.kind in _CONSTRUCTED and (cls := _built_class(entry)) is not None
    )
    return sorted(
        f"{_name(cls)} is built by {count} registrations"
        for cls, count in built.items()
        if count > 1 and _is_adapter(cls)
    )


def _built_class(entry: Registration) -> type | None:
    if entry.kind is Kind.SERVICE:
        return cast("type", entry.source)
    return entry.key if isinstance(entry.key, type) else None


#: Value objects, refusals and null objects, built wherever wanted (``TranscriptCaps``, ``StoreScope``,
#: ``ConfigError``, ``DisabledPlatformTracing``), the stateless system clock, and the config-key tables each config
#: module declares; ``EventBroker`` has a store-free ``create_app`` fallback.
REPEATABLE_CONSTRUCTIONS = frozenset(
    {
        "TranscriptCaps",
        "EventBroker",
        "ConfigError",
        "StoreScope",
        "DisabledPlatformTracing",
        "SystemMonotonicClock",
        "ConfigRegistry",
    }
)

#: The modules that construct what a graph owns outside the container, each by the spec end-state class of what they
#: build: the host-free app lane builds the values it hands its graph as context, and ``runner init`` the hub clients
#: it adds a host through before any host graph exists, over the HTTP client it opens; the store-file reach, the ingest
#: over it and the invariant tool open bounded store capability over a file or an engine their caller holds; the
#: loop's typed driver context defaults the standalone tick's fields.
CONSTRUCTION_CLASSES: Mapping[Path, EndState] = {
    Path("runner/app.py"): EndState.BORROWED_VALUE,
    Path("runner/cli/runtime.py"): EndState.BORROWED_VALUE,
    Path("runner/store/store_files.py"): EndState.BOUNDED_STORE_CAPABILITY,
    Path("runner/runner_ingest.py"): EndState.BOUNDED_STORE_CAPABILITY,
    Path("tools/invariants.py"): EndState.BOUNDED_STORE_CAPABILITY,
    Path("runner/loop/context.py"): EndState.TYPED_DRIVER_CONTEXT,
}


@dataclass(frozen=True)
class OwnedClasses:
    """What every recorded graph owns, by canonical name: the graphs each class is constructed in by a ``service``,
    ``factory`` or ``resource`` registration — a factory merely projecting a member of what it is handed constructs
    nothing — each registered provider's graphs and the classes it provides, and the context keys, borrowed from
    their opener."""

    owners: Mapping[str, frozenset[int]]
    providers: Mapping[str, tuple[frozenset[int], frozenset[str]]]
    contexts: frozenset[str]
    #: The names each class's registered providers call: a builder of the class they delegate to.
    delegates: Mapping[str, frozenset[str]]


def owned_classes(registries: Sequence[RecordingRegistry]) -> OwnedClasses:
    """The classes ``registries`` own, the providers that build them and the context keys they borrow."""
    owners: dict[str, set[int]] = {}
    graphs: dict[str, set[int]] = {}
    provided: dict[str, set[str]] = {}
    contexts: set[str] = set()
    delegates: dict[str, set[str]] = {}
    for index, registry in enumerate(registries):
        for entry in registry.entries:
            if entry.kind is Kind.CONTEXT and isinstance(entry.key, type):
                contexts.add(_qualified(entry.key))
            if entry.kind not in _CONSTRUCTED:
                continue
            built = [cls for cls in _types_in(entry.key) if cls is not type(None)]
            if entry.kind is not Kind.SERVICE:
                provider = _qualified(entry.source)
                graphs.setdefault(provider, set()).add(index)
                provided.setdefault(provider, set()).update(_qualified(cls) for cls in built)
                if _projects(entry.source):
                    continue
            if (cls := _built_class(entry)) is not None:
                owners.setdefault(_qualified(cls), set()).add(index)
                if entry.kind is not Kind.SERVICE:
                    delegates.setdefault(_qualified(cls), set()).update(_called(entry.source))
    return OwnedClasses(
        {name: frozenset(each) for name, each in owners.items()},
        {name: (frozenset(graphs[name]), frozenset(provided[name])) for name in graphs},
        frozenset(contexts),
        {name: frozenset(each) for name, each in delegates.items()},
    )


def _parsed(source: object) -> ast.stmt | None:
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(cast("Callable[..., object]", source))))
    except (OSError, TypeError):
        return None
    return tree.body[0]


def _called(source: object) -> set[str]:
    """The last name of each function or method ``source`` calls."""
    function = _parsed(source)
    if function is None:
        return set()
    return {
        node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Attribute, ast.Name))
    }


def _projects(source: object) -> bool:
    """Whether ``source`` only returns what it is handed or a member of it, never a construction."""
    function = _parsed(source)
    if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    returns = [node.value for node in ast.walk(function) if isinstance(node, ast.Return)]
    return bool(returns) and all(value is not None and _member(value) for value in returns)


def _member(node: ast.expr) -> bool:
    if isinstance(node, ast.IfExp):
        return _member(node.body) and _member(node.orelse)
    return isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Constant))


def unregistered_constructions(
    source_root: Path, owned: OwnedClasses, *, classes: Mapping[Path, EndState] = CONSTRUCTION_CLASSES
) -> list[str]:
    """Each call under ``source_root`` constructing a class a graph owns by registration, outside one of that class's
    registered providers, a provider whose graphs own no other instance of it, an area wiring module, or a module
    ``classes`` classifies: the container builds it. A class's own module and adapter package, and a builder annotated
    to return it, may construct it; context keys are their opener's to build, and :data:`REPEATABLE_CONSTRUCTIONS` are
    value objects."""
    problems: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root)
        module = _module(relative)
        if _is_area_wiring(module) or "tests" in relative.parts or relative in classes:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        bindings = _bindings(module, path.name == "__init__.py", tree)
        for call, nodes, enclosing in _calls(tree):
            target = _canonical(_target(call.func, bindings))
            if target is None or target not in owned.owners or target in owned.contexts:
                continue
            if target.rpartition(".")[2] in REPEATABLE_CONSTRUCTIONS:
                continue
            if any(_provides(owned, f"{module}.{each}", target) for each in enclosing):
                continue
            if _constructs_its_own(module, target) or _builds(nodes, target, bindings, owned.delegates.get(target, ())):
                continue
            problems.append(f"{relative}:{call.lineno}: constructs {target}")
    return problems


def _provides(owned: OwnedClasses, provider: str, target: str) -> bool:
    """Whether ``provider`` is registered and either provides ``target`` or sits in no graph owning another one."""
    if provider not in owned.providers:
        return False
    graphs, provided = owned.providers[provider]
    return target in provided or not graphs & owned.owners[target]


def _constructs_its_own(module: str, target: str) -> bool:
    """Whether ``module`` is ``target``'s own — its named constructors — or an adapter's ``internal`` package
    aggregating the adapters beside it."""
    defining = target.rpartition(".")[0]
    if defining == module:
        return True
    parts = module.split(".")
    if "internal" not in parts:
        return False
    package = ".".join(parts[: parts.index("internal") + 1])
    return defining.startswith(f"{package}.")


def _calls(tree: ast.Module) -> Iterator[tuple[ast.Call, list[ast.AST], list[str]]]:
    """Each call in ``tree`` with the functions and classes enclosing it and their qualified names, innermost last."""

    def visit(
        node: ast.AST, nodes: list[ast.AST], scope: list[str]
    ) -> Iterator[tuple[ast.Call, list[ast.AST], list[str]]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qualified = ".".join([*(scope[-1:] if scope else []), child.name])
                yield from visit(child, [*nodes, child], [*scope, qualified])
                continue
            if isinstance(child, ast.Call):
                yield child, nodes, scope
            yield from visit(child, nodes, scope)

    yield from visit(tree, [], [])


def _builds(enclosing: list[ast.AST], target: str, bindings: Mapping[str, str], delegates: Iterable[str]) -> bool:
    """Whether the innermost function enclosing a construction of ``target`` is a builder of it that one of its
    registered providers delegates to: named among ``delegates`` and annotated to return it."""
    functions = [node for node in enclosing if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not functions or functions[-1].name not in delegates or functions[-1].returns is None:
        return False
    returns = functions[-1].returns
    if isinstance(returns, ast.Constant) and isinstance(returns.value, str):
        returns = ast.parse(returns.value, mode="eval").body
    return _canonical(_target(returns, bindings)) == target


def _bindings(module: str, package: bool, tree: ast.Module) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] = f"{module}.{node.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bindings[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom):
            base = _absolute(module, package, node)
            for alias in node.names:
                bindings[alias.asname or alias.name] = f"{base}.{alias.name}"
    return bindings


def _absolute(module: str, package: bool, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = module.split(".")
    anchor = parts if package else parts[:-1]
    anchor = anchor[: len(anchor) - (node.level - 1)]
    return ".".join([*anchor, *([node.module] if node.module else [])])


def _target(expr: ast.expr, bindings: Mapping[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name) or expr.id not in bindings:
        return None
    return ".".join((bindings[expr.id], *reversed(parts)))


def _qualified(obj: object) -> str:
    return f"{getattr(obj, '__module__', '')}.{_name(obj)}"


@cache
def _canonical(target: str | None) -> str | None:
    """``target``'s defining name when it names a class of an imported module, resolving a re-export to the module
    that defines it; the graphs are recorded first, so every module defining an owned class is imported."""
    if target is None or not target.startswith("blizzard."):
        return None
    parts = target.split(".")
    for split in range(len(parts) - 1, 0, -1):
        found: object = sys.modules.get(".".join(parts[:split]))
        if found is None:
            continue
        for attribute in parts[split:]:
            found = getattr(found, attribute, None)
        return _qualified(found) if isinstance(found, type) else None
    return None


#: The runner's edge registrar: it registers the providers that read the shared runner vocabulary, build a client, a
#: thread pool or harnesses, or join two areas.
EDGE_REGISTRAR = Path("runner/edge_wiring.py")

#: Every root that composes areas and registers nothing itself: the hub's, the CLI's and the runner host's, but the
#: edge registrar.
REGISTRATION_FREE_ROOTS: frozenset[Path] = (PROCESS_ROOTS | frozenset(HUB_ROOTS)) - {EDGE_REGISTRAR}

#: The runner packages that are edges, not areas: the served app's roles and route edge.
_RUNNER_EDGE_PACKAGES = frozenset({"api"})


def edge_admission_violations(registry: RecordingRegistry) -> list[str]:
    """Each constructed registration ``registry`` records — the edge registrar's — whose provider reads no shared runner
    vocabulary (a type of a top-level runner module or of the served app's edge package), builds no system resource
    from nothing, and joins no two runner areas, but reads or builds exactly one area's: such a service belongs in that
    area's wiring."""
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in _CONSTRUCTED:
            continue
        parameters = list(_parameters(entry.source))
        if not parameters:
            continue
        named = [
            *(each for parameter in parameters for each in _named_types(parameter.annotation)),
            *_named_types(entry.key),
        ]
        areas = {_runner_area(each) for each in named} - {None}
        if "" not in areas and len(areas) == 1:
            problems.append(f"{_name(entry.source)} reads and builds only the {areas.pop()} area's")
    return problems


def _parameters(source: object) -> Iterable[inspect.Parameter]:
    return inspect.signature(cast("Callable[..., object]", source), eval_str=True).parameters.values()


def _named_types(annotation: object) -> Iterator[type]:
    origin = get_origin(annotation)
    if isinstance(origin, type):
        yield origin
    if isinstance(annotation, type):
        yield annotation
    for argument in get_args(annotation):
        yield from _named_types(argument)


def _runner_area(cls: type) -> str | None:
    """The runner area ``cls`` belongs to, ``""`` for the shared runner vocabulary, ``None`` outside the runner."""
    parts = cls.__module__.split(".")
    if parts[:2] != ["blizzard", "runner"]:
        return None
    if len(parts) == 3 or parts[2] in _RUNNER_EDGE_PACKAGES:
        return ""
    return parts[2]
