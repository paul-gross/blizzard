"""Guard helpers for registered graphs and registry import boundaries.

Each helper returns the problems it finds, empty when none, so a caller asserts on the whole list and a planted case can
prove the helper fails what it should. The graph helpers take a ``RecordingRegistry``; the boundary helpers scan source."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import sys
import textwrap
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import cache
from pathlib import Path
from types import UnionType
from typing import cast, get_args, get_origin, get_type_hints

from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import OWNING, Kind, RecordingRegistry, Registration
from winter_fleet.foundation.registry.internal.translation import (
    GraphRefused,
    ProcessLifetimes,
    build_container,
)
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver, ScopeValues
from winter_fleet.hub.api.auth_session import AdmittedTenant
from winter_fleet.hub.process_root import HubProcess
from winter_fleet.hub.scopes.tenants import TenantContainers
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.runner.api.app_roles import ServedRunnerView
from winter_fleet.runner.composition import (
    HostProcess,
)
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.stores import HostReadStores, HostStores, RunnerStores

_INTERFACE = "winter_fleet.foundation.registry.interface"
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
    module under ``hub/api/`` or ``runner/api/``, or the runner app module (``src/winter_fleet/runner/app.py``), may import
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


#: What a domain area's wiring may import beyond the domain itself: the foundation and the tenancy vocabulary.
_DOMAIN_WIRING_REACH = ("winter_fleet.hub.domain.", "winter_fleet.foundation.", "winter_fleet.hub.tenancy")


#: The registry interface's names a module registers with. ``Lifetime`` and ``ServiceAbsent`` alone register nothing.
_REGISTRATION_NAMES = frozenset({"Registry", "Ref", "port"})


def _imports_registration_names(path: Path) -> bool:
    """Whether ``path`` imports a registration name from the registry interface, or the interface module whole."""
    package, _, module = _INTERFACE.rpartition(".")
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import) and any(alias.name == _INTERFACE for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            names = {alias.name for alias in node.names}
            if node.module == _INTERFACE and names & (_REGISTRATION_NAMES | {"*"}):
                return True
            if node.module == package and module in names:
                return True
    return False


def wiring_boundary_violations(source_root: Path, *, roots: frozenset[Path] = PROCESS_ROOTS) -> list[str]:
    """Wiring modules (those importing the registry interface) that reach another area's wiring or an adapter; domain
    wiring reaching beyond the domain, the foundation and the tenancy vocabulary; and runner area wiring, a module named
    ``wiring`` or ``*_wiring``, reaching beyond the registry interface, the store-refusal label and its own package, except the process command
    wiring's clock role; and any other runner module importing a registration name. An adapter package's own wiring may
    import its ``internal/``; the process ``roots`` are exempt."""
    problems: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root)
        if relative.parts[:2] == _REGISTRY_PACKAGE or relative in roots:
            continue
        imports = _imports(path)
        if _INTERFACE not in imports:
            continue
        own_area = _module(relative).rpartition(".")[0]
        if (
            relative.parts[0] == "runner"
            and not _is_area_wiring(_module(relative))
            and _imports_registration_names(path)
        ):
            problems.append(f"{relative}: imports a registration name outside area wiring and the process roots")
        reported: set[str] = set()
        for name in sorted(imports):
            if not name.startswith("winter_fleet."):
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
                        "winter_fleet.foundation.clock",
                        "winter_fleet.foundation.flags",
                        "winter_fleet.foundation.logging",
                        "winter_fleet.foundation.roles",
                        "winter_fleet.foundation.trace_export.settings",
                    }
                )
                and not (
                    relative == Path("runner/store/wiring.py")
                    and name
                    in {
                        "winter_fleet.foundation.clock",
                        "winter_fleet.foundation.roles",
                        "winter_fleet.runner.process.probe",
                        "winter_fleet.runner.stores",
                        "winter_fleet.runner.transactions",
                    }
                )
                and not (
                    relative == Path("runner/harness/wiring.py")
                    and name
                    in {
                        "winter_fleet.foundation.clock",
                        "winter_fleet.foundation.config_keys",
                        "winter_fleet.foundation.roles",
                        "winter_fleet.runner.config_table",
                        "winter_fleet.runner.process.child_env",
                        "winter_fleet.runner.process.child_processes",
                        "winter_fleet.runner.process.probe",
                    }
                )
                and name != _INTERFACE
                and not (relative == Path("runner/process/wiring.py") and name == "winter_fleet.foundation.clock")
                and name != own_area
                and not name.startswith(f"{own_area}.")
                and name.rpartition(".")[0] not in imports
            ):
                problems.append(f"{relative}: imports {name} from outside its own package")
    return problems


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
    origin = get_origin(annotation)
    if isinstance(origin, type):
        yield origin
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
    return ".".join(["winter_fleet", *parts])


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

#: The retired service bags' and locators' names, which no parameter type may reintroduce.
RETIRED_LOCATOR_NAMES = frozenset(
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
        "ChunkReadStores",
        "RunnerWiring",
        "HostedServices",
        "LegacyRegistry",
    }
)

#: The loop driver's providers: they assemble the typed driver state ``LoopContext``, so they alone take its bundles.
LOOP_DRIVER_PROVIDERS: frozenset[str] = frozenset({"winter_fleet.runner.loop_wiring.loop_context_factory"})


class EndState(Enum):
    """The spec end-state class a non-key parameter type holds."""

    LIFECYCLE_OWNER = "lifecycle owner"
    TYPED_DRIVER_CONTEXT = "typed driver context"
    BORROWED_VALUE = "borrowed value"
    PLAIN_RECORD = "plain record"
    REQUEST_VALUE = "request value"
    BOUNDED_STORE_CAPABILITY = "bounded store capability"


#: The parameter types a provider or route takes that are classified by end-state class rather than registered.
PARAMETER_CLASSES: Mapping[object, EndState] = {
    RunnerStores: EndState.TYPED_DRIVER_CONTEXT,
    HostStores: EndState.TYPED_DRIVER_CONTEXT,
    AdmittedTenant: EndState.REQUEST_VALUE,
    HubSettingsGraph: EndState.BORROWED_VALUE,
    RunnerProcess: EndState.LIFECYCLE_OWNER,
    ServedRunnerView: EndState.PLAIN_RECORD,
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


def bundled_keys(cls: object, keys: Collection[object]) -> list[object]:
    """The registered ``keys`` typing the fields of ``cls`` when it is a field-only record — a class whose public
    surface is its fields, with no public method or property — each ``T | None`` field unwrapped; empty otherwise."""
    if not isinstance(cls, type):
        return []
    record = cast("type[object]", cls)
    if not _field_only(record):
        return []
    declared = _fields(record)
    try:
        hints = get_type_hints(record.__init__ if declared is None else record)
    except (NameError, TypeError):
        return []
    fields = declared if declared is not None else [name for name in hints if name != "return"]
    found: list[object] = []
    for name in fields:
        hint = hints.get(name)
        arguments = [each for each in get_args(hint) if each is not type(None)] if isinstance(hint, UnionType) else []
        each = arguments[0] if len(arguments) == 1 else hint
        if each in keys:
            found.append(each)
    return found


def _fields(cls: type[object]) -> list[str] | None:
    """The declared fields of a dataclass or named tuple, ``None`` for a plain class, whose fields are its
    constructor's parameters."""
    if dataclasses.is_dataclass(cls):
        return [field.name for field in dataclasses.fields(cls)]
    named = getattr(cls, "_fields", None)
    if issubclass(cls, tuple) and isinstance(named, tuple):
        return list(cast("tuple[str, ...]", named))
    return None


def _field_only(cls: type[object]) -> bool:
    if issubclass(cls, Enum) or getattr(cls, "_is_protocol", False):
        return False
    fields = set(_fields(cls) or ())
    for owner in cls.__mro__:
        if owner in (object, tuple):
            continue
        for name, member in vars(owner).items():
            if (name.startswith("_") and name != "__call__") or name in fields:
                continue
            if callable(member) or isinstance(member, (property, classmethod, staticmethod)):
                return False
    return True


def service_bundle_violations(registry: RecordingRegistry) -> list[str]:
    """Each registered or context key that is a field-only record holding two or more of the graph's registered keys
    — a bag of services handed whole — unless :data:`PARAMETER_CLASSES` classifies it."""
    keys = {entry.key for entry in registry.entries}
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in OWNING or entry.key in PARAMETER_CLASSES:
            continue
        held = bundled_keys(entry.key, keys)
        if len(held) >= 2:
            problems.append(f"{_name(entry.key)} bundles {', '.join(sorted(_name(each) for each in held))}")
    return sorted(set(problems))


#: The concrete adapter packages: a class defined under an ``internal`` package, or in the runner's store adapter.
def _is_adapter(cls: type) -> bool:
    parts = cls.__module__.split(".")
    return "internal" in parts or cls.__module__.startswith("winter_fleet.runner.store.")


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
    if isinstance(entry.key, type):
        return entry.key
    origin = get_origin(entry.key)
    return origin if isinstance(origin, type) and origin is not UnionType else None


#: Value objects, refusals and null objects, built wherever wanted (``TranscriptCaps``, ``StoreScope``,
#: ``ConfigError``, ``DisabledPlatformTracing``), the stateless system clock, and the config-key tables each config
#: module declares; ``EventBroker`` has a host-free ``create_app`` fallback.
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
    while isinstance(expr, ast.Subscript):
        expr = expr.value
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
    if target is None or not target.startswith("winter_fleet."):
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

#: The name prefix ``unsupplied`` gives each declaration it makes.
_UNSUPPLIED = "unsupplied_"

#: The runner packages that are edges, not areas: the served app's roles and route edge.
_RUNNER_EDGE_PACKAGES = frozenset({"api"})


#: The modules an edge provider may be defined in: the runner's composition and its loop wiring.
EDGE_PROVIDER_HOMES = frozenset({"winter_fleet.runner.composition", "winter_fleet.runner.loop_wiring"})


def edge_admission_violations(registry: RecordingRegistry) -> list[str]:
    """Each constructed registration ``registry`` records — the edge registrar's — defined outside
    :data:`EDGE_PROVIDER_HOMES`, an ``unsupplied`` declaration aside, or whose provider reads no shared runner
    vocabulary (a type of a top-level runner module or of the served app's edge package), builds no system resource
    from nothing, and joins no two runner areas, but reads or builds exactly one area's: such a service belongs in that
    area's wiring. An ``unsupplied`` declaration builds nothing, so it is judged by the key it owns."""
    problems: list[str] = []
    for entry in registry.entries:
        if entry.kind not in _CONSTRUCTED:
            continue
        unsupplied = _name(entry.source).startswith(_UNSUPPLIED)
        if not unsupplied and entry.source.__module__ not in EDGE_PROVIDER_HOMES:
            problems.append(
                f"{_name(entry.source)} is defined in {entry.source.__module__}, outside the provider homes"
            )
        parameters = list(_parameters(entry.source))
        if not parameters and not unsupplied:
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
    if parts[:2] != ["winter_fleet", "runner"]:
        return None
    if len(parts) == 3 or parts[2] in _RUNNER_EDGE_PACKAGES:
        return ""
    return parts[2]


class SlotClass(Enum):
    """Why an ``app.state`` slot is held outside the container."""

    #: Orchestrates the app's lifespan: its shutdown signal, the graphs and children it closes, what it runs.
    LIFECYCLE = "lifecycle"
    #: The handle a request bridge resolves the request's scope through.
    BRIDGE = "bridge"


#: The ``app.state`` slots each app holds, by its module relative to the source root, and the class of each.
APP_STATE_SLOTS: Mapping[Path, Mapping[str, SlotClass]] = {
    Path("runner/app.py"): {
        "shutdown": SlotClass.LIFECYCLE,
        "host_free": SlotClass.LIFECYCLE,
        "host_free_runners": SlotClass.LIFECYCLE,
        "host_resolver": SlotClass.BRIDGE,
    },
    Path("hub/app.py"): {
        "hub_process": SlotClass.BRIDGE,
        "shutdown": SlotClass.LIFECYCLE,
        "platform_tracing": SlotClass.LIFECYCLE,
        "flow_driver": SlotClass.LIFECYCLE,
        "hosted_cleanup": SlotClass.LIFECYCLE,
    },
}

#: The request bridges reading ``app.state``, each against the app whose slots it reads.
APP_STATE_BRIDGES: Mapping[Path, Path] = {
    Path("runner/api/wiring.py"): Path("runner/app.py"),
    Path("hub/api/resolution.py"): Path("hub/app.py"),
}


def _state_slot(node: ast.expr) -> str | None:
    """The slot ``node`` names when it is ``app.state.<slot>`` or ``<x>.app.state.<slot>``."""
    if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Attribute):
        return None
    state = node.value
    if state.attr != "state":
        return None
    owner = state.value
    if (isinstance(owner, ast.Name) and owner.id == "app") or (
        isinstance(owner, ast.Attribute) and owner.attr == "app"
    ):
        return node.attr
    return None


def _resolver_get(node: ast.expr, resolved: set[str]) -> bool:
    """Whether ``node`` evaluates to what a ``resolver.get(...)`` returned — the call itself, or a name bound from
    one — on any branch of a conditional."""
    if isinstance(node, ast.IfExp):
        return _resolver_get(node.body, resolved) or _resolver_get(node.orelse, resolved)
    if isinstance(node, ast.Name):
        return node.id in resolved
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and (
            (isinstance(node.func.value, ast.Name) and node.func.value.id == "resolver")
            or (isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "resolver")
        )
    )


def _own_statements(scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Each node in ``scope``'s body outside any function nested in it."""
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    pending: list[ast.AST] = [node for node in scope.body if not isinstance(node, nested)]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, nested))


def _slot_assignments(
    relative: Path, scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef, held: Mapping[str, SlotClass]
) -> Iterator[str]:
    """Each assignment in ``scope`` of an ``app.state`` slot ``held`` does not classify, or of a service the scope
    resolved — directly or through a name it bound from a ``resolver.get(...)``."""
    nodes = list(_own_statements(scope))
    resolved = {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _resolver_get(node.value, set())
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    for node in nodes:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            slot = _state_slot(target)
            if slot is None:
                continue
            if slot not in held:
                yield f"{relative}:{node.lineno}: sets the unclassified slot {slot!r}"
            elif _resolver_get(node.value, resolved):
                yield f"{relative}:{node.lineno}: sets {slot!r} to a resolved service"


def app_state_slot_violations(
    source_root: Path,
    *,
    slots: Mapping[Path, Mapping[str, SlotClass]] = APP_STATE_SLOTS,
    bridges: Mapping[Path, Path] = APP_STATE_BRIDGES,
) -> list[str]:
    """Each ``app.state.<slot> = …`` in an app module of ``slots`` naming a slot it does not classify or assigning what
    a ``resolver.get(...)`` returned — a service, which reaches its consumers through the container — and each slot a
    bridge of ``bridges`` reads that its app does not classify."""
    problems: list[str] = []
    for relative, held in slots.items():
        tree = ast.parse((source_root / relative).read_text(), filename=str(relative))
        for scope in ast.walk(tree):
            if isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
                problems.extend(_slot_assignments(relative, scope, held))
    for relative, app in bridges.items():
        tree = ast.parse((source_root / relative).read_text(), filename=str(relative))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and (slot := _state_slot(node)) is not None and slot not in slots[app]:
                problems.append(f"{relative}:{node.lineno}: reads the unclassified slot {slot!r}")
    return sorted(problems)


#: The route edges a handler-locator scan covers, relative to the source root.
HANDLER_EDGES: tuple[Path, ...] = (Path("hub/api"), Path("runner/api"))

#: The request bridges, by module and name: the only functions that reach a resolver or the request's container.
REQUEST_BRIDGES: frozenset[tuple[Path, str]] = frozenset(
    {
        (Path("hub/api/resolution.py"), "process_request"),
        (Path("hub/api/resolution.py"), "request_scope"),
        (Path("hub/api/resolution.py"), "admit_tenant_scope"),
        (Path("runner/api/wiring.py"), "bind_runner"),
        (Path("runner/api/resolution.py"), "host_request"),
    }
)

#: The names of the request-state slot dishka resolves through: the literal and the constants that hold it.
_RESOLVER_STATE_NAMES = frozenset({"dishka_container", "RESOLVER_STATE", "_RESOLVER_STATE"})


def _returns_a_resolver(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    returns = function.returns
    if isinstance(returns, ast.Constant) and isinstance(returns.value, str):
        returns = ast.parse(returns.value, mode="eval").body
    names = {_name(each) for each in RESOLVER_TYPES}
    return returns is not None and any(
        (isinstance(each, ast.Name) and each.id in names) or (isinstance(each, ast.Attribute) and each.attr in names)
        for each in ast.walk(returns)
    )


def _is_resolver_state(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id in _RESOLVER_STATE_NAMES) or (
        isinstance(node, ast.Constant) and node.value in _RESOLVER_STATE_NAMES
    )


def handler_locator_violations(
    source_root: Path,
    *,
    edges: Iterable[Path] = HANDLER_EDGES,
    bridges: frozenset[tuple[Path, str]] = REQUEST_BRIDGES,
) -> list[str]:
    """Each locator-shaped reach under the route ``edges`` outside a request bridge of ``bridges``: a ``.resolver``
    access, a call of a function annotated to return a generic resolver or process handle (``RESOLVER_TYPES``), and
    a read or write of the request's ``dishka_container`` — directly, or through ``setattr``/``getattr`` with it or
    a constant naming it."""
    modules = sorted(path for edge in edges for path in (source_root / edge).rglob("*.py"))
    trees = {path: ast.parse(path.read_text(), filename=str(path)) for path in modules}
    locators = {
        node.name
        for tree in trees.values()
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _returns_a_resolver(node)
    }
    problems: list[str] = []
    for path, tree in trees.items():
        relative = path.relative_to(source_root)
        bridged = {name for module, name in bridges if module == relative}
        for node, enclosing in _walk_enclosed(tree):
            if any(each in bridged for each in enclosing):
                continue
            if isinstance(node, ast.Attribute) and node.attr == "resolver":
                problems.append(f"{relative}:{node.lineno}: reads .resolver")
            elif isinstance(node, ast.Attribute) and node.attr == "dishka_container":
                problems.append(f"{relative}:{node.lineno}: reaches the request's container")
            elif isinstance(node, ast.Call):
                called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
                if called in locators:
                    problems.append(f"{relative}:{node.lineno}: calls the locator {called}")
                elif called in ("setattr", "getattr") and len(node.args) >= 2 and _is_resolver_state(node.args[1]):
                    problems.append(f"{relative}:{node.lineno}: reaches the request's container")
    return sorted(problems)


def _walk_enclosed(tree: ast.Module) -> Iterator[tuple[ast.AST, list[str]]]:
    """Each node in ``tree`` with the names of the functions enclosing it."""

    def visit(node: ast.AST, enclosing: list[str]) -> Iterator[tuple[ast.AST, list[str]]]:
        for child in ast.iter_child_nodes(node):
            inner = (
                [*enclosing, child.name] if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else enclosing
            )
            yield child, inner
            yield from visit(child, inner)

    yield from visit(tree, [])
