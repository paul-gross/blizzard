"""``pass`` — the hub node that only routes: it does nothing and answers ``success``."""

from __future__ import annotations

from winter_fleet.hub.domain.actions.effects import IEffectSink, Pass
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.graph.actions import PASS
from winter_fleet.hub.forge.landing import VisitForges


class PassAction:
    spec = PASS

    async def take(self, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
        return Pass(choice="success")
