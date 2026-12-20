"""Re-broadcasting a landed fact batch on the SSE stream."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from winter_fleet.foundation import fact_payloads as bodies
from winter_fleet.foundation.fact_kinds import (
    ANSWER_DELIVERED,
    ESCALATION_RECORDED,
    EVENT_RECORDED,
    EXTERNAL_SUBSCRIPTION_USAGE_MISSED,
    EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED,
    LEASE_MINTED,
    QUESTION_ASKED,
    REQUEUE_NOTED,
    RUNNER_LOCALLY_PAUSED,
    RUNNER_LOCALLY_RESUMED,
    USAGE_RECORDED,
)
from winter_fleet.foundation.hub_event_types import ChunkChangeCause
from winter_fleet.hub.api.chunk_events import ChunkChanged
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader, ChunkFrameState
from winter_fleet.hub.domain.execution.facts import FactIngestResult, FencedPayload, PushedFact
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.facts import HostFactBatch, RawFact, RunnerFact, RunnerFactBatch

#: The ``chunk-changed`` cause for each chunk-scoped fact kind an ingest lands.
_CAUSE_BY_FACT_KIND: dict[str, ChunkChangeCause] = {
    QUESTION_ASKED: "question-asked",
    ANSWER_DELIVERED: "question-answered",
    ESCALATION_RECORDED: "escalated",
    LEASE_MINTED: "claimed",
}


class _RunnerArm(StrEnum):
    """How ``_publish_one`` publishes a runner-scoped fact kind."""

    PAUSE = "pause"
    EXTERNAL_USAGE = "external-usage"
    LOGGED = "logged"


#: The runner-scoped fact kinds — carrying no ``chunk_id`` — and the arm each dispatches to. The
#: chunk arm drops every kind named here, so a kind lands in exactly one place.
RUNNER_ARM_BY_FACT_KIND: dict[str, _RunnerArm] = {
    RUNNER_LOCALLY_PAUSED: _RunnerArm.PAUSE,
    RUNNER_LOCALLY_RESUMED: _RunnerArm.PAUSE,
    EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED: _RunnerArm.EXTERNAL_USAGE,
    EXTERNAL_SUBSCRIPTION_USAGE_MISSED: _RunnerArm.EXTERNAL_USAGE,
    EVENT_RECORDED: _RunnerArm.LOGGED,
}

#: The chunk-scoped fact kinds — each routed through the chunk arm on its payload's ``chunk_id``.
CHUNK_SCOPED_FACT_KINDS = frozenset(
    {LEASE_MINTED, ESCALATION_RECORDED, QUESTION_ASKED, ANSWER_DELIVERED, USAGE_RECORDED, REQUEUE_NOTED}
)


def pushed_facts(batch: RunnerFactBatch | HostFactBatch) -> list[PushedFact]:
    """The batch's facts as the intake service reads them."""
    return [
        PushedFact(seq=fact.seq, kind=fact.kind, payload=None if isinstance(fact, RawFact) else fact.payload)
        for fact in batch.facts
    ]


@dataclass(frozen=True)
class IngestBroadcast:
    """One batch's stream side-effects, held across the ingest that lands it.

    Built *before* the batch lands, so it carries each touched chunk's prior status, and
    published after, once the ack names which facts were freshly applied."""

    frames: ChunkFrameLoader
    events: EventBroker
    #: The pushing runner — the bearer token's, never a body field.
    runner_id: str
    batch: RunnerFactBatch
    changes: dict[str, ChunkChanged]
    #: The pushing runner's registered name, as its principal carries it — no registry read.
    runner_name: str | None = None

    @classmethod
    def before_ingest(
        cls,
        frames: ChunkFrameLoader,
        events: EventBroker,
        runner_id: str,
        batch: RunnerFactBatch,
        *,
        runner_name: str | None = None,
    ) -> IngestBroadcast:
        """One pre-mutation snapshot per distinct chunk, reused across the batch — this is the
        hot path."""
        chunk_ids = [chunk_id for fact in batch.facts if (chunk_id := cls.chunk_arm_id(fact)) is not None]
        changes = ChunkChanged.before_many(frames, chunk_ids)
        return cls(
            frames=frames, events=events, runner_id=runner_id, batch=batch, changes=changes, runner_name=runner_name
        )

    def publish(self, result: FactIngestResult) -> None:
        applied = set(result.applied)
        applied_facts = [fact for fact in self.batch.facts if fact.seq in applied]
        chunk_ids = [cid for fact in applied_facts if (cid := self.chunk_arm_id(fact)) is not None]
        states = self.frames.states(chunk_ids)
        for fact in applied_facts:
            self._publish_one(fact, result.row_id_by_seq.get(fact.seq), states)

    @staticmethod
    def chunk_arm_id(fact: RunnerFact) -> str | None:
        """The chunk id ``_publish_one``'s chunk arm dispatches ``fact`` to, or ``None`` for
        a runner-scoped kind or a chunk-scoped payload missing its id."""
        if fact.kind in RUNNER_ARM_BY_FACT_KIND:
            return None
        if isinstance(
            fact.payload, FencedPayload | bodies.AnswerDelivered | bodies.RequeueNoted | bodies.UsageRecorded
        ):
            return fact.payload.chunk_id
        return None

    def _publish_one(self, fact: RunnerFact, row_id: int | None, states: dict[str, ChunkFrameState]) -> None:
        """The runner-scoped kinds dispatch first: carrying no ``chunk_id``, the chunk arm drops them."""
        arm = RUNNER_ARM_BY_FACT_KIND.get(fact.kind)
        if arm is _RunnerArm.PAUSE:
            self._runner_pause(fact, row_id)
        elif arm is _RunnerArm.EXTERNAL_USAGE:
            self.events.publish_runner_changed(self.runner_id, kind="external-usage", runner_name=self.runner_name)
        elif arm is _RunnerArm.LOGGED:
            pass  # already published by EventLogService.record
        else:
            chunk_id = self.chunk_arm_id(fact)
            if chunk_id is not None:
                self._chunk_changed(fact, row_id, chunk_id, states[chunk_id])

    def _runner_pause(self, fact: RunnerFact, row_id: int | None) -> None:
        """The frame carries the fact's own ``by``/``reason``, with the same ``by``
        default applied when the fact omits one."""
        if not isinstance(fact.payload, bodies.PauseReported):
            return
        self.events.publish_runner_changed(
            self.runner_id,
            kind="locally-paused" if fact.kind == RUNNER_LOCALLY_PAUSED else "locally-resumed",
            runner_name=self.runner_name,
            by=fact.payload.by,
            reason=fact.payload.reason,
            key=f"runner_local_pause_facts:{row_id}" if row_id is not None else None,
        )

    def _chunk_changed(self, fact: RunnerFact, row_id: int | None, chunk_id: str, state: ChunkFrameState) -> None:
        """Published on the fact rather than on a status *change*, so a fact that moves no status
        (``answer.delivered``) still stales the chunk read."""
        key = self._dedupe_key(fact, row_id, state)
        if isinstance(fact.payload, bodies.QuestionAskedFactPayload):
            self.events.publish_question_asked(
                chunk_id,
                fact.payload.question_id,
                key=key,
                project_id=state.chunk.project_id if state.chunk is not None else None,
            )
        change = self.changes[chunk_id]
        change.publish_from(state, cause=_CAUSE_BY_FACT_KIND.get(fact.kind), key=key)

    def _dedupe_key(self, fact: RunnerFact, row_id: int | None, state: ChunkFrameState) -> str | None:
        """The stream key a lost-ack replay of this fact dedupes against."""
        if isinstance(fact.payload, (bodies.QuestionAskedFactPayload, bodies.AnswerDelivered)):
            question_id = fact.payload.question_id
            table = "questions" if fact.kind == QUESTION_ASKED else "question_answers"
            return f"{table}:{question_id}"
        if fact.kind == ESCALATION_RECORDED:
            return f"escalations:{row_id}" if row_id is not None else None
        if fact.kind == LEASE_MINTED:
            # This site writes a `lease_facts` row, but its `claimed` cause maps to `route_created`
            # so a lost-ack replay dedupes against the live route.
            route = state.route
            if route is not None and route.route_id is not None:
                return f"route_created:{route.route_id}"
        return None
