"""A chunk's views less where its work runs: the runner, workspace, environments and host, which only a reader with the
tenant-wide view is told. A field a released client reads as a string or a list is emptied; every other is null."""

from __future__ import annotations

from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.wire.chunk import ChunkDetail, ChunkEscalationView, ChunkSummary
from winter_fleet.wire.decision import DecisionView
from winter_fleet.wire.question import QuestionView


def summary_without_runner(summary: ChunkSummary) -> ChunkSummary:
    return summary.model_copy(
        update={"runner_id": None, "runner_name": None, "workspace_id": None, "environment_count": 0}
    )


def question_without_runner(question: QuestionView) -> QuestionView:
    return question.model_copy(update={"runner_id": "", "runner_name": None})


def decision_without_runner(decision: DecisionView) -> DecisionView:
    return decision.model_copy(update={"imposed_by_runner_id": None, "imposed_by_runner_name": None})


def _escalation_without_runner(escalation: ChunkEscalationView) -> ChunkEscalationView:
    """Less what names the host's directories: the takeover commands, and the reason a scratch directory was refused."""
    refused = escalation.cause == EscalationCause.SCRATCH_DIRECTORY_REFUSED
    return escalation.model_copy(
        update={
            "takeover_command": "",
            "wrapped_takeover_command": "",
            "detail": None if refused else escalation.detail,
        }
    )


def detail_without_runner(detail: ChunkDetail) -> ChunkDetail:
    escalation, decision = detail.escalation, detail.decision
    return detail.model_copy(
        update={
            "route": None,
            "usage": [each.model_copy(update={"runner_id": None}) for each in detail.usage],
            "questions": [question_without_runner(each) for each in detail.questions],
            "decision": decision_without_runner(decision) if decision is not None else None,
            "runner_requeues": [each.model_copy(update={"runner_name": None}) for each in detail.runner_requeues],
            "escalation": _escalation_without_runner(escalation) if escalation is not None else None,
        }
    )
