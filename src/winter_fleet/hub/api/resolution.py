"""The request bridge between a route and the hub's container: which resolver a request resolves its services through.

Every route borrows the process scope's resolver first (:func:`process_request`); a tenant route's admitted request then
replaces it with a request scope opened beneath its tenant's scope (:func:`request_scope`), closed when the request
completes or is cancelled — never closing the tenant. A registration the store-free graph declares absent answers
``503`` (:func:`refuse_absent_service`)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, NoReturn

from fastapi import Request
from starlette.responses import Response

from winter_fleet.foundation.registry.interface import ServiceAbsent
from winter_fleet.foundation.registry.scopes import ScopeValues
from winter_fleet.hub.api import problems
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException, problem_http_exception
from winter_fleet.hub.tenancy import StoreScope

if TYPE_CHECKING:
    from winter_fleet.hub.process_root import HubProcess

#: The ``request.state`` attribute dishka's FastAPI integration resolves through.
_RESOLVER_STATE = "dishka_container"


def hub_process(request: Request) -> HubProcess:
    """The hub process the app was built over."""
    return request.app.state.hub_process


def shutdown_event(request: Request) -> asyncio.Event:
    """The event set when the app begins shutting down."""
    return request.app.state.shutdown


async def process_request(request: Request) -> None:
    """An app-level dependency: the request resolves through the process scope, borrowed and never closed here."""
    setattr(request.state, _RESOLVER_STATE, hub_process(request).resolver)


def admit_tenant_scope(request: Request, scope: StoreScope) -> None:
    """Open ``scope``'s tenant scope, admitting a request to it. Raises ``UnknownTenant`` or ``TenantClosed`` for a
    tenant that cannot be opened."""
    hub_process(request).tenants.open(scope)


@contextmanager
def request_scope(request: Request, scope: StoreScope) -> Generator[None]:
    """Resolve ``request`` through a request scope beneath ``scope``'s tenant scope until the block exits, then close
    that request scope alone. Raises ``UnknownTenant`` or ``TenantClosed`` for a tenant that cannot be opened."""
    child = hub_process(request).tenants.request(scope, ScopeValues())
    setattr(request.state, _RESOLVER_STATE, child.resolver)
    try:
        yield
    finally:
        child.close()


async def refuse_absent_service(request: Request, exc: Exception) -> Response:
    """Answer a resolution of a service the store-free graph lacks as the store's unavailability."""
    assert isinstance(exc, ServiceAbsent)
    return await problem_http_exception(request, ProblemHTTPException(problems.hub_store_unavailable_problem))


def unavailable_service(label: str) -> NoReturn:
    """Refuse a branch that needs a service the process did not open."""
    raise ServiceAbsent(label)


def present[T](service: T | None, label: str) -> T:
    """``service``, or the store's unavailability when the process did not open it."""
    if service is None:
        unavailable_service(label)
    return service
