"""The resolver a hub request currently resolves through, for tests that inspect a request's scope."""

from __future__ import annotations

from fastapi import Request

from winter_fleet.foundation.registry.scopes import Resolver

#: The ``request.state`` attribute dishka's FastAPI integration resolves through.
_RESOLVER_STATE = "dishka_container"


def request_resolver(request: Request) -> Resolver:
    """The resolver ``request`` currently resolves through: the process scope's, or its admitted request scope's."""
    return getattr(request.state, _RESOLVER_STATE)
