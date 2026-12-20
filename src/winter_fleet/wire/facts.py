"""Store-and-forward facts and acknowledgements on the runner and host lanes."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from winter_fleet.foundation import fact_payloads as bodies
from winter_fleet.wire.base import WireModel


class RawFact(BaseModel):
    """Unknown kind or malformed body: admission belongs to the individual sequence."""

    seq: int
    kind: str
    payload: object = {}


class LeaseMintedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["lease.minted"]
    payload: bodies.LeaseMinted


class EscalationRecordedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["escalation.recorded"]
    payload: bodies.EscalationRecorded


class QuestionAskedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["question.asked"]
    payload: bodies.QuestionAskedFactPayload


class AnswerDeliveredFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["answer.delivered"]
    payload: bodies.AnswerDelivered


class RequeueNotedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["requeue.noted"]
    payload: bodies.RequeueNoted


class RunnerPausedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["runner.locally_paused"]
    payload: bodies.PauseReported = bodies.PauseReported()


class RunnerResumedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["runner.locally_resumed"]
    payload: bodies.PauseReported = bodies.PauseReported()


class UsageRecordedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["usage.recorded"]
    payload: bodies.UsageRecorded


class EventRecordedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["event.recorded"]
    payload: bodies.EventRecorded


class UsageSampledFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["external_subscription_usage.sampled"]
    payload: bodies.UsageSampled


class UsageMissedFact(BaseModel):
    seq: bodies.StoredFactInteger
    kind: Literal["external_subscription_usage.missed"]
    payload: bodies.UsageMissed


type KnownFact = Annotated[
    LeaseMintedFact
    | EscalationRecordedFact
    | QuestionAskedFact
    | AnswerDeliveredFact
    | RequeueNotedFact
    | RunnerPausedFact
    | RunnerResumedFact
    | UsageRecordedFact
    | EventRecordedFact
    | UsageSampledFact
    | UsageMissedFact,
    Field(discriminator="kind"),
]
type RunnerFact = Annotated[KnownFact | RawFact, Field(union_mode="left_to_right")]


class RunnerFactBatch(BaseModel):
    """A runner's push of one-or-more buffered facts, ordered by seq — attributed to the runner
    its bearer token names; the body carries no runner id."""

    facts: list[RunnerFact]


class RunnerFactAck(WireModel):
    """The hub's per-batch acknowledgement against its high-water mark.

    ``high_water`` is the new mark after this batch; ``applied``/``already_applied`` partition
    the pushed seqs, and ``rejected`` names seqs refused for a non-idempotency reason. ``route_ended`` is the subset of
    ``rejected`` refused because the fact's chunk has no live route."""

    runner_id: str
    high_water: int
    applied: list[int] = []
    already_applied: list[int] = []
    rejected: list[int] = []
    route_ended: list[int] = []


class HostFactBatch(BaseModel):
    """A host's push of one-or-more buffered facts, ordered by seq — attributed to the host its bearer token names;
    the body carries no host id. The item shape is the runner lane's."""

    facts: list[RunnerFact]


class HostFactAck(WireModel):
    """The hub's per-batch acknowledgement against the host's own high-water mark.

    ``high_water`` is the new mark after this batch; ``applied``/``already_applied`` partition the pushed seqs, and
    ``rejected`` names seqs refused for a non-idempotency reason."""

    host_id: str
    high_water: int
    applied: list[int] = []
    already_applied: list[int] = []
    rejected: list[int] = []
