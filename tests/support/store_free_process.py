"""Run a built hub app over the store-free process, as an app whose store is not wired answers."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

from fastapi import FastAPI

from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing
from winter_fleet.hub.api.trace_continuation import TraceGatedFastAPI
from winter_fleet.hub.app import trace_principal_check
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery.action_registry import SHIPPED_ACTIONS
from winter_fleet.hub.process_root import open_store_free


@contextmanager
def store_free(app: FastAPI) -> Generator[None]:
    """``app`` serves through a store-free hub process until the block exits."""
    process = app.state.hub_process
    gate = cast(TraceGatedFastAPI, app)
    checker = gate.principal_check
    config = process.resolver.get(HubConfig)
    free = open_store_free(
        clock=SystemClock(),
        config=config,
        platform_tracing=DisabledPlatformTracing(),
        environ={},
        actions=SHIPPED_ACTIONS,
    )
    app.state.hub_process = free
    gate.principal_check = trace_principal_check(free, config)
    try:
        yield
    finally:
        app.state.hub_process = process
        gate.principal_check = checker
        free.close()
