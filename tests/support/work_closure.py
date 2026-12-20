"""Names the unit and component halves of the work-item closure tests share."""

from __future__ import annotations

from datetime import UTC, datetime

from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.work_items.closure import CloseDrainSweep, CloseIntentDrainer, IReadCloseIntentCorpus
from winter_fleet.hub.tenancy import TenantId

NOW = datetime(2026, 8, 1, tzinfo=UTC)


FAKE_TENANT = TenantId("ten_close_drain")


def sweep_over(
    corpus: IReadCloseIntentCorpus, drainer: CloseIntentDrainer, clock: IClock, *, interval_seconds: int = 60
) -> CloseDrainSweep:
    """The hub's drain pass over ``corpus``, handing every tenant's due intents to ``drainer``."""
    return CloseDrainSweep(
        interval=lambda: interval_seconds, corpus=corpus, tenant=lambda _tenant: drainer, clock=clock
    )
