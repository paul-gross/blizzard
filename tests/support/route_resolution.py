"""Every route's container dependencies, resolved at the lifetime the route runs in.

A route reaches the container through each ``inject_sync`` callable in its dependency tree, whose ``FromDishka``
parameters name the types it resolves. A hub route whose tree admits a tenant
(:func:`~winter_fleet.hub.api.auth_session.tenant_request`) resolves them beneath that tenant's scope, every other hub
route through the process scope. Each helper returns the problems it finds."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Callable, Collection, Generator, Iterator
from dataclasses import dataclass
from types import UnionType
from typing import Annotated, Any, cast, get_args, get_origin, get_type_hints

from dishka import FromDishka
from fastapi import FastAPI, Request
from fastapi.dependencies.models import Dependant

from tests.support.container_guards import PARAMETER_CLASSES, EndState, bundled_keys
from tests.support.runner_client import live_api_routes
from winter_fleet.foundation.registry.interface import Lifetime, ServiceAbsent, port
from winter_fleet.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from winter_fleet.hub.api.auth_session import tenant_request
from winter_fleet.hub.tenancy import StoreScope, TenantId

#: The marker ``FromDishka`` annotates a parameter with.
_MARKER: type[object] = type(cast("object", get_args(FromDishka[object])[1]))

#: The tenant a route's tenant scope is opened for; the scope reads no store, so the tenant need not exist.
_TENANT = TenantId("ten_00000000000000000000000000")


@dataclass(frozen=True)
class RouteDependency:
    """One type a route resolves through the container, whether the route runs beneath an admitted tenant, and
    whether the callable declaring it is asynchronous."""

    route: str
    tenant: bool
    dependency: type[Any] | UnionType
    asynchronous: bool = False

    @property
    def runner(self) -> bool:
        """Whether the route is served on a runner's lane, under ``/runners/{id}``."""
        return self.route.split(" ")[1].startswith("/runners/")


def _calls(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    if dependant.call is not None:
        yield dependant.call
    for child in dependant.dependencies:
        yield from _calls(child)


def _original(call: Callable[..., Any]) -> Callable[..., Any] | None:
    return getattr(call, "__dishka_orig_func__", None)


def _container_types(call: Callable[..., Any]) -> Iterator[type[Any] | UnionType]:
    original = _original(call)
    if original is None:
        return
    for hint in get_type_hints(original, include_extras=True).values():
        if get_origin(hint) is Annotated and any(isinstance(meta, _MARKER) for meta in hint.__metadata__):
            yield get_args(hint)[0]


def _name(dependency: type[Any] | UnionType) -> str:
    return str(dependency) if isinstance(dependency, UnionType) else dependency.__qualname__


def route_dependencies(app: FastAPI) -> list[RouteDependency]:
    """Every type each of ``app``'s routes resolves through the container, each route named by the full path it
    answers at."""
    found: list[RouteDependency] = []
    for path, route in live_api_routes(app):
        calls = list(_calls(route.dependant))
        tenant = tenant_request in calls
        name = f"{sorted(route.methods or ())[0]} {path}"
        seen: set[type[Any] | UnionType] = set()
        for call in calls:
            asynchronous = inspect.iscoroutinefunction(_original(call))
            for dependency in _container_types(call):
                if dependency not in seen:
                    seen.add(dependency)
                    found.append(RouteDependency(name, tenant, dependency, asynchronous))
    return found


def unresolved_runner_app_dependencies(
    dependencies: list[RouteDependency], process: OwnedChild, runner: OwnedChild
) -> list[str]:
    """Each runner-app route dependency that does not resolve where its route resolves it: a ``/runners/{id}``
    route's from ``runner``, a served runner's child, every other route's from ``process``, the host's."""
    problems: list[str] = []
    for each in dependencies:
        resolver, where = (runner.resolver, "the runner") if each.runner else (process.resolver, "the process")
        try:
            resolver.get(each.dependency)
        except Exception as error:  # every refusal is a finding this gate reports
            problems.append(f"{each.route}: {_name(each.dependency)} in {where}: {type(error).__name__}")
    return problems


def unserved_runner_dependencies(dependencies: list[RouteDependency], served: Collection[object]) -> list[str]:
    """Each ``/runners/{id}`` route dependency whose exact key is not among ``served``, the keys a runner builds as it
    is wired: a route's ``X | None`` is its own key, so ``X`` standing in ``served`` does not cover it."""
    return [
        f"{each.route}: {_name(each.dependency)} is not wired with the runner"
        for each in dependencies
        if each.runner and each.dependency not in served
    ]


def unanswered_host_free_dependencies(
    dependencies: list[RouteDependency], process: OwnedChild, runner: OwnedChild
) -> list[str]:
    """Each runner-app route dependency the host-free graph neither resolves nor refuses as absent, where its route
    resolves it: a ``/runners/{id}`` route's from ``runner``, a host-free runner child, every other route's
    from ``process``. Any other refusal answers ``500``, not the absent service's ``503``."""
    problems: list[str] = []
    for each in dependencies:
        resolver = runner.resolver if each.runner else process.resolver
        try:
            resolver.get(each.dependency)
        except ServiceAbsent:
            continue
        except Exception as error:  # any other refusal is a finding this gate reports
            problems.append(f"{each.route}: {_name(each.dependency)} is not absent: {type(error).__name__}")
    return problems


def non_eager_async_dependencies(dependencies: list[RouteDependency], eager: Collection[object]) -> list[str]:
    """Each dependency an asynchronous callable declares that is not among ``eager``, the host services the host root
    builds when it opens: resolving anything else would build it on the event loop."""
    return [
        f"{each.route}: {_name(each.dependency)} is not built eagerly"
        for each in dependencies
        if each.asynchronous and each.dependency not in eager
    ]


def unresolved_route_dependencies(dependencies: list[RouteDependency], process: OwnedChild) -> list[str]:
    """Each route dependency that does not resolve at its route's lifetime beneath ``process``."""
    tenant = open_child(
        process,
        lifetime=Lifetime.TENANT,
        owner=_TENANT,
        values=ScopeValues((supply(port(StoreScope), StoreScope(_TENANT)),)),
    )
    request = open_child(tenant, lifetime=Lifetime.REQUEST, owner=_TENANT, values=ScopeValues())
    problems: list[str] = []
    try:
        for each in dependencies:
            resolver = request.resolver if each.tenant else process.resolver
            try:
                resolver.get(each.dependency)
            except Exception as error:  # every refusal is a finding this gate reports
                where = "a tenant request" if each.tenant else "the process"
                problems.append(f"{each.route}: {_name(each.dependency)} in {where}: {type(error).__name__}")
    finally:
        request.close()
        tenant.close()
    return problems


def _returned(call: Callable[..., Any]) -> object:
    """What ``call`` hands its dependant: a class's instance, else its return annotation, a generator's yield."""
    if isinstance(call, type):
        return call
    try:
        returned = get_type_hints(_original(call) or call).get("return")
    except (NameError, TypeError):
        return None
    if get_origin(returned) in (Generator, Iterator, AsyncIterator):
        return get_args(returned)[0]
    return returned


def _bundle(returned: object, keys: Collection[object]) -> bool:
    """Whether ``returned`` is a field-only record or a tuple holding two or more of ``keys``."""
    if get_origin(returned) is tuple:
        return sum(1 for each in get_args(returned) if _unwrapped(each) in keys) >= 2
    return len(bundled_keys(returned, keys)) >= 2


def _unwrapped(hint: object) -> object:
    arguments = [each for each in get_args(hint) if each is not type(None)] if isinstance(hint, UnionType) else []
    return arguments[0] if len(arguments) == 1 else hint


def _admitted(dependant: Dependant) -> bool:
    """Whether ``dependant`` is an ``inject_sync`` callable whose every parameter is a ``FromDishka`` key, a request
    value or another such dependency."""
    return dependant.call is not None and _original(dependant.call) is not None and _clean(dependant)


def _clean(dependant: Dependant) -> bool:
    """Whether every parameter of ``dependant``'s callable is a ``FromDishka`` key, a request value — the ``Request``,
    a path, query, header or cookie parameter, or a type classified a request value — or a dependency whose own
    parameters are all such; a dependency over request values alone hands a request value."""
    if dependant.call is None:
        return False
    function = _original(dependant.call) or dependant.call
    try:
        hints = get_type_hints(function, include_extras=True)
        plain = get_type_hints(function)
    except (NameError, TypeError):
        return False
    request_values = {
        each.name
        for each in (
            *dependant.path_params,
            *dependant.query_params,
            *dependant.header_params,
            *dependant.cookie_params,
        )
    }
    children = {child.name: child for child in dependant.dependencies}
    for name in inspect.signature(function).parameters:
        hint: Any = hints.get(name)
        if get_origin(hint) is Annotated and any(isinstance(meta, _MARKER) for meta in hint.__metadata__):
            continue
        if name in request_values or plain.get(name) is Request:
            continue
        if PARAMETER_CLASSES.get(plain.get(name)) is EndState.REQUEST_VALUE:
            continue
        child = children.get(name)
        if child is not None and _clean(child):
            continue
        return False
    return True


def _dependants(dependant: Dependant) -> Iterator[Dependant]:
    for child in dependant.dependencies:
        yield child
        yield from _dependants(child)


def service_bundle_route_violations(app: FastAPI, keys: Collection[object]) -> list[str]:
    """Each route or gate dependency of ``app`` returning a field-only record or a tuple of two or more of ``keys`` —
    a bag of services — unless it is an ``inject_sync`` callable whose every parameter is a ``FromDishka`` key, a
    request value or another such dependency."""
    problems: set[str] = set()
    for path, route in live_api_routes(app):
        name = f"{sorted(route.methods or ())[0]} {path}"
        for each in _dependants(route.dependant):
            if each.call is None or not _bundle(_returned(each.call), keys) or _admitted(each):
                continue
            problems.add(f"{name}: {getattr(each.call, '__qualname__', repr(each.call))} hands a bag of services")
    return sorted(problems)
