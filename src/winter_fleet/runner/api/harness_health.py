"""The runner-local harness-health diagnostics — ``GET /api/harness-health``.

Every configured harness binding's computed availability, its withholding cause when
unavailable, and every declared degradation regardless — the same evaluation its
registration push advertises to the hub as a single boolean. Reads the composition root's
own cache (``bzh:controller-read-only``), triggering no fresh probe of its own."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter

from winter_fleet.runner.harness.health import reported_health
from winter_fleet.runner.harness.health_cache import IReadHarnessHealth
from winter_fleet.runner.harness.registry import ICurrentHarnessRegistry, IHarnessKnownRegistry
from winter_fleet.wire.runner_status import HarnessHealthListResponse
from winter_fleet.wire.runner_status import HarnessHealthView as HarnessHealthViewWire

router = APIRouter(prefix="/api", tags=["runner"])


@router.get("/harness-health", response_model=HarnessHealthListResponse)
@inject_sync
def list_harness_health(harnesses: FromDishka[ICurrentHarnessRegistry]) -> HarnessHealthListResponse:
    """Every configured harness binding's own computed health."""
    return harness_health_list(harnesses)


def harness_health_list(current: ICurrentHarnessRegistry) -> HarnessHealthListResponse:
    harnesses, health = current.snapshot()
    return _health_list(harnesses, health)


def _health_list(harnesses: IHarnessKnownRegistry, health: IReadHarnessHealth) -> HarnessHealthListResponse:
    items: list[HarnessHealthViewWire] = []
    for harness_id in harnesses.known_harnesses:
        result = reported_health(harness_id, health.get(harness_id))
        items.append(
            HarnessHealthViewWire(
                harness_id=harness_id,
                version=health.displayed_version(harness_id),
                available=result.available,
                cause=result.cause.value if result.cause is not None else None,
                degradations=[d.summary for d in result.degradations],
                admitted_range=health.admitted_range(harness_id),
            )
        )
    return HarnessHealthListResponse(items=items)
