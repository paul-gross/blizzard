"""The request bridge between a route and the host's container: a request on a host-root lane resolves its services
through the host's process scope (:func:`host_request`), borrowed and never closed here; one on a runner's lane through
that runner's child, which :func:`~winter_fleet.runner.api.wiring.bind_runner` attaches. A registration the host-free
graph declares absent answers ``503`` (:func:`refuse_absent_service`); a runner child closed mid-request answers the
``404`` a withdrawn runner does (:func:`refuse_closed_runner`)."""

from __future__ import annotations

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from starlette.responses import Response

from winter_fleet.foundation.registry.interface import Lifetime, ScopeClosed, ServiceAbsent
from winter_fleet.runner.api.wiring import RESOLVER_STATE, host_resolver, not_wired, unknown_runner


async def host_request(request: Request) -> None:
    """A host-root lane dependency, and the human gate's: the request resolves through the host's process scope —
    unless a runner's lane already bound it to that runner's child, beneath the scope, which the gate on a runner's
    own route then resolves through."""
    if getattr(request.state, RESOLVER_STATE, None) is None:
        setattr(request.state, RESOLVER_STATE, host_resolver(request))


async def refuse_absent_service(request: Request, exc: Exception) -> Response:
    """Answer a resolution of a service the host-free graph lacks as that service not being wired."""
    assert isinstance(exc, ServiceAbsent)
    return await http_exception_handler(request, not_wired(exc.label))


async def refuse_closed_runner(request: Request, exc: Exception) -> Response:
    """Answer a resolution refused by a closed runner child as that runner withdrawn; any other closed scope is
    raised on."""
    assert isinstance(exc, ScopeClosed)
    if exc.lifetime is not Lifetime.RUNNER:
        raise exc
    return await http_exception_handler(request, unknown_runner(exc.owner))
