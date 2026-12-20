"""The usage-limit floor's refusal: a runner that spends a subscription refuses a clear of its own floor."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel

from winter_fleet.wire.problem import CommonProblemMembers


class RunnerSpendsSubscription(BaseModel):
    """The ``detail`` of a runner's refused floor clear: ``slug`` names the subscription whose floor to clear instead;
    ``message`` says so in the operator's words."""

    slug: str
    message: str


class RunnerSpendsSubscriptionProblem(
    CommonProblemMembers[Literal["urn:blizzard:problem:runner-spends-subscription"], RunnerSpendsSubscription]
):
    """The ``409`` of a runner's floor clear while it spends a subscription. Its ``detail`` stays the object the
    refusal has always carried, which a client before problem details reads."""

    status: int | None = None


RUNNER_SPENDS_SUBSCRIPTION: Final = "urn:blizzard:problem:runner-spends-subscription"


FLOOR_PROBLEM_TYPES: frozenset[str] = frozenset({RUNNER_SPENDS_SUBSCRIPTION})
