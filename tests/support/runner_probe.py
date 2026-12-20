"""A probe route on a runner's lane, for tests of how a runner route resolves its services from that runner's child."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, FastAPI

from winter_fleet.runner.app import Lane

PROBE_PATH = "/api/probe"


def mount_runner_probe(app: FastAPI, endpoint: Callable[..., Any]) -> None:
    """Mount ``endpoint`` at :data:`PROBE_PATH` under every runner's prefix, behind the binding every runner lane
    mounts behind, ahead of the served web shell."""
    router = APIRouter()
    router.add_api_route(PROBE_PATH, endpoint, methods=["GET"])
    mounted = len(app.router.routes)
    Lane((), (router,), per_runner=True).mount(app)
    probe = app.router.routes[mounted:]
    del app.router.routes[mounted:]
    app.router.routes[:0] = probe
