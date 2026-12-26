"""The census of the view routes' reads (``blizzard-context:/architecture/system-shape/tenancy.md``,
``bzh:tenant-scoped-store``): a route that shows more than one project's rows reads them through the request's narrowed
reads, opened for its own gate's verb, and never through a port its tenant's callers share.

A view route is a human tenant ``GET``. One gated across the tenant shows the tenant's own rows to a caller who may see
them all, so it reads the tenant's ports. Every other one takes none of them outside its gate, unless
:data:`~tests.support.route_classes.OWED_NARROWING` lists it by name; an entry for a route that no longer takes one is
stale and fails."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from typing import Any

import pytest
from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from tests.support.route_classes import HUB_LEVEL, HUMAN, OWED_NARROWING, api_routes
from tests.support.route_resolution import container_types
from tests.support.scaffolding import build_hub
from winter_fleet.auth_core import Permission
from winter_fleet.foundation.registry.interface import Lifetime
from winter_fleet.foundation.registry.internal.recording import Kind, RecordingRegistry, Registration
from winter_fleet.hub.api.access import anywhere, gate, gate_of, request_access
from winter_fleet.hub.api.auth_session import tenant_bound, tenant_request
from winter_fleet.hub.api.narrowed import Viewed, narrowed, narrows
from winter_fleet.hub.api.project_params import query_project
from winter_fleet.hub.auth.reach import TENANT
from winter_fleet.hub.auth.users import IReadUserRepository
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.process_root import register_hub
from winter_fleet.hub.scopes.narrowed import INarrowedReadsOpener

#: The tenant-lifetime keys a view route may take: the opener itself, and the hub's people, who are no project's.
_SHARED = frozenset({INarrowedReadsOpener, IReadUserRepository})


def _reads(dependant: Dependant) -> Iterator[Dependant]:
    """Every dependency beneath ``dependant`` that reads what the route answers: all but the ones admitting the
    request — its tenant, its caller's access, its gate, and the project ``?project=`` names, given as an id alone."""
    yield dependant
    for child in dependant.dependencies:
        if (
            child.call in (tenant_bound, tenant_request, request_access, query_project)
            or gate_of(child.call) is not None
        ):
            continue
        yield from _reads(child)


def breach(route: APIRoute, tenants: Collection[object]) -> str | None:
    """How ``route`` breaks the rule: it takes one of ``tenants``, the keys its tenant's callers share, or opens its
    narrowed reads for a verb its gate does not check. ``None`` for a route that keeps it."""
    gates = [spec for spec in _gates(route.dependant) if spec.verb is not None]
    if len(gates) == 1 and gates[0].at == "tenant":
        return None
    reads = list(_reads(route.dependant))
    taken = {
        key
        for each in reads
        if each.call is not None
        for key in container_types(each.call)
        if key in tenants and key not in _SHARED
    }
    if taken:
        return f"takes the tenant's {', '.join(sorted(_name(key) for key in taken))}"
    verbs = {verb for each in reads if (verb := narrows(each.call)) is not None}
    checked = {spec.verb for spec in gates}
    if verbs - checked:
        return f"narrows by {', '.join(sorted(verbs))}, gated on {', '.join(sorted(map(str, checked)))}"
    return None


def _gates(dependant: Dependant) -> Iterator[Any]:
    for child in dependant.dependencies:
        spec = gate_of(child.call)
        if spec is not None:
            yield spec
        yield from _gates(child)


def _name(key: Any) -> str:
    return getattr(key, "__qualname__", str(key))


def tenant_keys(registry: RecordingRegistry) -> frozenset[object]:
    """Every key ``registry`` answers with an instance of its tenant's lifetime, an alias onto one included."""
    entries = {entry.key: entry for entry in registry.entries}

    def owner(entry: Registration) -> Registration:
        return entry if entry.kind is not Kind.ALIAS else owner(entries[entry.target_key])

    return frozenset(key for key, entry in entries.items() if owner(entry).lifetime is Lifetime.TENANT)


@pytest.fixture(scope="module")
def tenants() -> frozenset[object]:
    """Every key the store-backed hub registers at its tenant's lifetime."""
    registry = RecordingRegistry()
    register_hub(registry, store_backed=True)
    return tenant_keys(registry)


@pytest.fixture(scope="module")
def breaches(tmp_path_factory: pytest.TempPathFactory, tenants: frozenset[object]) -> dict[tuple[str, str], str]:
    """Each view route that breaks the rule, and how."""
    app = build_hub(tmp_path_factory.mktemp("census")).wired_app
    routes = {("GET", route.path): route for route in api_routes(app) if "GET" in (route.methods or ())}
    views = [key for key in HUMAN if key[0] == "GET" and key not in HUB_LEVEL]
    return {key: found for key in views if (found := breach(routes[key], tenants)) is not None}


def test_every_view_route_reads_through_the_requests_narrowed_reads(breaches: dict[tuple[str, str], str]) -> None:
    assert {key: found for key, found in breaches.items() if key not in OWED_NARROWING} == {}


def test_every_owed_route_still_owes(breaches: dict[tuple[str, str], str]) -> None:
    assert sorted(OWED_NARROWING - breaches.keys()) == []


def test_the_census_fails_a_route_that_reads_the_tenants_ports_or_narrows_by_another_verb() -> None:
    router = APIRouter()
    in_reach = [Depends(gate(Permission.FLEET_VIEW, at=anywhere))]

    @inject_sync
    def beneath(projects: FromDishka[IReadProjectRepository]) -> None: ...

    @router.get("/shared", dependencies=in_reach)
    @inject_sync
    def shared(projects: FromDishka[IReadProjectRepository]) -> None: ...

    @router.get("/nested", dependencies=[*in_reach, Depends(beneath)])
    def nested(reads: Viewed) -> None: ...

    @router.get("/other", dependencies=[*in_reach, Depends(narrowed(Permission.TRANSCRIPT_READ))])
    def other() -> None: ...

    @router.get("/tenant", dependencies=[Depends(gate(Permission.FLEET_VIEW, at=TENANT))])
    @inject_sync
    def tenant(projects: FromDishka[IReadProjectRepository]) -> None: ...

    @router.get("/right", dependencies=in_reach)
    @inject_sync
    def right(reads: Viewed, users: FromDishka[IReadUserRepository]) -> None: ...

    app = FastAPI()
    app.include_router(router)
    shared_keys = frozenset({IReadProjectRepository, IReadUserRepository, INarrowedReadsOpener})

    assert {route.path: found for route in api_routes(app) if (found := breach(route, shared_keys)) is not None} == {
        "/shared": "takes the tenant's IReadProjectRepository",
        "/nested": "takes the tenant's IReadProjectRepository",
        "/other": "narrows by transcript:read, gated on fleet:view",
    }
