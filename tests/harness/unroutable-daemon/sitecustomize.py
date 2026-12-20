"""A deliberately incompatible action implementation, loaded only by the disposable hub.

The catalogue still advertises the graph's authored answer, as it would for a
carried-over graph after an action implementation changes. The daemon's real
router must handle the unexpected answer without a corrupt store.
"""

from winter_fleet.hub.delivery.actions.test_actions import AnswerAction
from winter_fleet.hub.domain.actions.effects import IEffectSink, Pass
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.forge.landing import VisitForges


async def answer_unadvertised(self: AnswerAction, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
    return Pass(choice="unadvertised")


AnswerAction.take = answer_unadvertised
