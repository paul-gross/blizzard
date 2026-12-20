"""Pure rules of the hub-bound outbound buffer — which kinds are submissions, the payload each
fact kind takes, the ack transition table, and the claim outcome's one-arm invariant. No store,
no clock."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TypedDict, Unpack

import pytest

from tests.support.factory_fields import LeaseFields
from tests.support.runner_fakes import make_envelope
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.runner.hub.client import ClaimConflict, ClaimedRoute, RouteClaimOutcome
from winter_fleet.runner.hub.outbound import OutboundFacts
from winter_fleet.runner.hub.outbound_buffer import (
    COMPLETION_KIND,
    DECISION_KIND,
    OUTBOUND_TRANSITIONS,
    BufferedFact,
    OutboundFactEntry,
    answer_delivered_payload,
    command_failed_event,
    escalation_payload,
    event_payload,
    lease_minted_payload,
    question_asked_payload,
    submission_payload,
    transcript_truncated_event,
)
from winter_fleet.runner.leases.asks import OpenAsk
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.transactions import RunnerReadTransaction, RunnerTransaction

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _lease(**overrides: Unpack[LeaseFields]) -> Lease:
    fields: LeaseFields = {
        "lease_id": "lease_1",
        "chunk_id": "ch_1",
        "graph_id": "gr_1",
        "node_id": "nd_build",
        "node_name": "build",
        "epoch": 3,
        "retries_max": 2,
        "created_at": _T0,
        "pid": 100,
        "process_start_time": "start-100",
        "session_id": "sess-lease",
        "harness_id": "claude-code",
    }
    fields.update(overrides)
    return Lease(**fields)


def _fact(kind: str) -> BufferedFact:
    return BufferedFact(seq=1, kind=kind, chunk_id="ch_1", lease_id="lease_1", payload="{}", created_at=_T0)


def test_completion_and_decision_are_submissions() -> None:
    assert _fact(COMPLETION_KIND).is_submission is True
    assert _fact(DECISION_KIND).is_submission is True
    assert _fact("event.recorded").is_submission is False
    assert _fact(COMPLETION_KIND).is_completion is True
    assert _fact(DECISION_KIND).is_completion is False


def test_ack_transition_table() -> None:
    assert {"pending": frozenset({"ack"}), "acked": frozenset()} == OUTBOUND_TRANSITIONS


def test_lease_minted_payload() -> None:
    assert lease_minted_payload("ch_1", "lease_1", epoch=3, route_token="tok") == {
        "chunk_id": "ch_1",
        "epoch": 3,
        "lease_id": "lease_1",
        "route_token": "tok",
    }


def test_escalation_payload() -> None:
    payload = escalation_payload(
        _lease(),
        takeover="claude --resume s",
        wrapped_takeover="cd /w && claude --resume s",
        cause=next(iter(EscalationCause)),
        detail="stuck",
        route_token=None,
    )
    assert payload == {
        "chunk_id": "ch_1",
        "epoch": 3,
        "lease_id": "lease_1",
        "takeover_command": "claude --resume s",
        "wrapped_takeover_command": "cd /w && claude --resume s",
        "cause": str(next(iter(EscalationCause))),
        "detail": "stuck",
        "route_token": None,
    }


def _ask(*, session_id: str | None, harness_id: str | None) -> OpenAsk:
    return OpenAsk(
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="q_1",
        question="which?",
        options=["a", "b"],
        session_id=session_id,
        asked_at=_T0,
        harness_id=harness_id,
    )


def test_question_asked_payload_falls_back_to_lease_session() -> None:
    payload = question_asked_payload(_lease(), _ask(session_id=None, harness_id=None), route_token="tok")
    assert payload == {
        "question_id": "q_1",
        "chunk_id": "ch_1",
        "node_id": "nd_build",
        "session_id": "sess-lease",
        "harness_id": "claude-code",
        "epoch": 3,
        "lease_id": "lease_1",
        "question": "which?",
        "options": ["a", "b"],
        "asked_at": "2026-01-01T00:00:00+00:00",
        "route_token": "tok",
    }


def test_question_asked_payload_prefers_the_asks_own_session() -> None:
    payload = question_asked_payload(_lease(), _ask(session_id="sess-ask", harness_id="opencode"), route_token=None)
    assert (payload["session_id"], payload["harness_id"]) == ("sess-ask", "opencode")


def test_answer_delivered_payload() -> None:
    assert answer_delivered_payload(_lease(), "q_1") == {"chunk_id": "ch_1", "question_id": "q_1"}


def test_submission_payload_wraps_the_rendered_submission() -> None:
    assert submission_payload({"choice": "done"}) == {"submission": {"choice": "done"}}


def test_command_failed_payload_caps_stderr_tail() -> None:
    fields = command_failed_event(command="make", stderr_tail="x" * 1990 + "y" * 20)
    assert fields.kind == "command-failed"
    assert fields.message == "command failed: make"
    assert fields.detail == {"command": "make", "stderr_tail": "x" * 1980 + "y" * 20}


def test_command_failed_payload_with_no_stderr() -> None:
    assert command_failed_event(command="make", stderr_tail="").detail == {"command": "make", "stderr_tail": ""}


def test_transcript_truncated_payload_text() -> None:
    fields = transcript_truncated_event(segment_id="seg_1", reason="hub-capped")
    assert fields.kind == "transcript-truncated"
    assert fields.message == "transcript segment seg_1 truncated — hub-capped"
    assert fields.detail == {"segment_id": "seg_1", "reason": "hub-capped"}


def test_route_claim_outcome_requires_exactly_one() -> None:
    with pytest.raises(ValueError, match="exactly one arm, not 0"):
        RouteClaimOutcome()
    with pytest.raises(ValueError, match="exactly one arm, not 2"):
        RouteClaimOutcome(
            claimed=ClaimedRoute(
                chunk_id="ch_1",
                runner_id="r1",
                workspace_id="ws1",
                environment_ids=[],
                envelope=make_envelope("ch_1", "build", node_id="nd_build", choices=[]),
                route_token="rtok",
            ),
            conflict=ClaimConflict(chunk_id="ch_1", held_by_runner_id="r2"),
        )
    assert RouteClaimOutcome(conflict=ClaimConflict(chunk_id="ch_1", held_by_runner_id="r2")).won is False


class _EventFields(TypedDict):
    chunk_id: str | None
    lease_id: str | None
    node_name: str | None
    message: str
    detail: Mapping[str, object] | None


_EVENT_FIELDS: _EventFields = {
    "chunk_id": "ch_1",
    "lease_id": "lease_1",
    "node_name": "build",
    "message": "make failed",
    "detail": {"command": "make"},
}


def test_event_payload_carries_every_field() -> None:
    assert event_payload(kind="command-failed", **_EVENT_FIELDS) == {
        "severity": "warning",
        "kind": "command-failed",
        "chunk_id": "ch_1",
        "lease_id": "lease_1",
        "node_name": "build",
        "message": "make failed",
        "detail": {"command": "make"},
    }


@dataclass
class _RecordingOutbound:
    """An :class:`IWriteOutboundRepository` that records each enqueued row; nothing else is exercised."""

    rows: list[dict[str, object]] = field(default_factory=list[dict[str, object]])

    def enqueue_outbound(
        self,
        *,
        kind: str,
        chunk_id: str | None,
        lease_id: str | None,
        payload: str,
        created_at: datetime,
        transaction: RunnerTransaction | None = None,
    ) -> int:
        self.rows.append(
            {"kind": kind, "chunk_id": chunk_id, "lease_id": lease_id, "payload": payload, "created_at": created_at}
        )
        return len(self.rows)

    def submission_buffered(self, lease_id: str, *, transaction: RunnerReadTransaction | None = None) -> bool:
        return False

    def pending_submission_lease_ids(self, *, transaction: RunnerReadTransaction | None = None) -> set[str]:
        raise NotImplementedError

    def pending_shell_chunks(self, *, after: int, limit: int) -> dict[int, str]:
        raise NotImplementedError

    def pending_outbound(
        self,
        *,
        limit: int | None = None,
        after: int = 0,
        through: int | None = None,
        defer_submissions: set[str] | None = None,
    ) -> list[BufferedFact]:
        raise NotImplementedError

    def pending_outbound_count(self) -> int:
        raise NotImplementedError

    def recent_outbound(self, limit: int) -> list[OutboundFactEntry]:
        raise NotImplementedError

    def ack_outbound(self, seq: int, *, acked_at: datetime) -> None:
        raise NotImplementedError

    def ack_shell_mint(
        self, seq: int, lease_id: str, *, acked_at: datetime, transaction: RunnerTransaction | None = None
    ) -> bool:
        raise NotImplementedError

    def ack_outbound_batch(self, seqs: list[int], *, acked_at: datetime) -> None:
        raise NotImplementedError

    def prune_outbound(self, *, now: datetime, retention: timedelta) -> int:
        raise NotImplementedError


class _NoTokens:
    """An :class:`IReadTokenRepository` an event never consults."""

    def route_token(self, chunk_id: str) -> str | None:
        raise NotImplementedError

    def lease_token_hash(self, lease_id: str) -> str | None:
        raise NotImplementedError

    def lease_for_token_hash(self, token_hash: str) -> str | None:
        raise NotImplementedError


@dataclass
class _OutboundOnlyStores:
    outbound: _RecordingOutbound = field(default_factory=_RecordingOutbound)
    tokens: _NoTokens = field(default_factory=_NoTokens)


@dataclass
class _OutboundOnlyContext:
    stores: _OutboundOnlyStores = field(default_factory=_OutboundOnlyStores)
    clock: FixedClock = field(default_factory=lambda: FixedClock(_T0))
    events: None = None


def test_outbound_event_enqueues_the_event_payload_under_its_chunk_and_lease() -> None:
    ctx = _OutboundOnlyContext()
    OutboundFacts(ctx).event(kind="command-failed", at=_T0, **_EVENT_FIELDS)
    [row] = ctx.stores.outbound.rows
    assert (row["kind"], row["chunk_id"], row["lease_id"], row["created_at"]) == (
        "event.recorded",
        "ch_1",
        "lease_1",
        _T0,
    )
    assert json.loads(str(row["payload"])) == event_payload(kind="command-failed", **_EVENT_FIELDS)
