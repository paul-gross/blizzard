"""Every route's container dependencies, resolved at the lifetime the route runs in.

A route reaches the container through each ``inject_sync`` callable in its dependency tree, whose ``FromDishka``
parameters name the types it resolves. A hub route whose tree admits a tenant
(:func:`~blizzard.hub.api.auth_session.tenant_request`) resolves them beneath that tenant's scope, every other hub route
through the process scope. A runner-app route under ``/runners/{id}`` resolves them from its runner's child, every
other runner-app route from the host's process scope; an asynchronous callable takes only what the host root builds
eagerly. Each helper returns the problems it finds."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from types import UnionType
from typing import Annotated, Any, cast, get_args, get_origin, get_type_hints

from dishka import FromDishka
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant

from blizzard.foundation.registry.interface import Lifetime, ServiceAbsent, port
from blizzard.foundation.registry.scopes import OwnedChild, ScopeValues, open_child, supply
from blizzard.hub.api.auth_session import tenant_request
from blizzard.hub.tenancy import StoreScope, TenantId
from tests.support.runner_client import live_api_routes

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


def unanswered_host_free_dependencies(
    dependencies: list[RouteDependency], process: OwnedChild, runner: OwnedChild
) -> list[str]:
    """Each runner-app route dependency the host-free graph neither resolves nor refuses as absent, where its route
    resolves it: a ``/runners/{id}`` route's from ``runner``, a store-less host-free runner child, every other route's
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
