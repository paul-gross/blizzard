"""The node-step wire bodies mapped at the fleet edge (``bzh:data-roles``): a runner's completion
and gate submission into the execution domain's models, and an envelope or an apply's outcome back
onto the wire."""

from __future__ import annotations

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.flags import Flags, without_off_fields
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.hub.domain.execution.envelope import CarriedArtifact, Envelope
from winter_fleet.hub.domain.execution.submissions import CheckOutcome, Completion, CompletionArtifact, GateSubmission
from winter_fleet.wire.completion import CompletionSubmission, SubmittedArtifact
from winter_fleet.wire.decision import DecisionSubmission
from winter_fleet.wire.envelope import (
    ApplyResponse,
    EnvelopeArtifact,
    EnvelopeChoice,
    GraphArtifact,
    NodeConfig,
    NodeEnvelope,
)
from winter_fleet.wire.graph import ProducesEntry, RotatePolicyView


def completion_of(submission: CompletionSubmission, *, runner_id: str) -> Completion:
    """The submission as the domain reads it, attributed to ``runner_id`` — the submitting bearer
    token's runner; the body's own ``runner_id`` is never read."""
    return Completion(
        choice=submission.choice,
        epoch=submission.epoch,
        runner_id=runner_id,
        from_node_id=submission.from_node_id,
        check_results=tuple(CheckOutcome(command=c.command, passed=c.passed) for c in submission.check_results),
        artifacts=_artifacts(submission.artifacts),
        decision_id=submission.decision_id,
        route_token=submission.route_token,
        lease_id=submission.lease_id,
        reason=submission.reason,
        reason_truncated=submission.reason_truncated,
    )


def gate_submission_of(submission: DecisionSubmission, *, runner_id: str) -> GateSubmission:
    """The submission as the domain reads it, attributed to ``runner_id`` — the submitting bearer
    token's runner; the body's own ``runner_id`` is never read."""
    return GateSubmission(
        from_node_id=submission.from_node_id,
        epoch=submission.epoch,
        runner_id=runner_id,
        check_results=tuple(CheckOutcome(command=c.command, passed=c.passed) for c in submission.check_results),
        artifacts=_artifacts(submission.artifacts),
        route_token=submission.route_token,
        lease_id=submission.lease_id,
    )


def _artifacts(artifacts: list[SubmittedArtifact]) -> tuple[CompletionArtifact, ...]:
    return tuple(
        CompletionArtifact(
            name=a.name,
            kind=a.kind,
            forge=a.forge,
            repo=a.repo,
            branch_name=a.branch_name,
            commit_hash=a.commit_hash,
            content=a.content,
            attached=a.attached,
        )
        for a in artifacts
    )


def apply_response(
    outcome: ApplyOutcome, *, detail: str | None, next_envelope: NodeEnvelope | None = None
) -> ApplyResponse:
    return ApplyResponse(outcome=outcome, next_envelope=next_envelope, detail=detail)


def node_envelope(envelope: Envelope, flags: Flags) -> NodeEnvelope:
    """The envelope as a runner is served it, each field whose flag is off at its default."""
    served = NodeEnvelope(
        chunk_id=envelope.chunk.chunk_id,
        graph_id=envelope.chunk.graph_id,
        graph_name=envelope.graph.name,
        epoch=envelope.epoch,
        node=_node_config(envelope),
        prompt=envelope.prompt,
        judgement_prompt=envelope.judgement_prompt,
        work_refs=envelope.work_refs,
        artifacts=carried_artifacts(envelope.carried_artifacts),
        graph_artifacts=[
            GraphArtifact(name=a.name, kind=ArtifactKind.ASSET, content=a.content) for a in envelope.graph.artifacts
        ],
    )
    return without_off_fields(served, flags)


def carried_artifacts(artifacts: list[CarriedArtifact]) -> list[EnvelopeArtifact]:
    return [
        EnvelopeArtifact(
            name=a.name,
            kind=a.kind,
            node_name=a.node_name,
            epoch=a.epoch,
            repo=a.repo,
            branch_name=a.branch_name,
            commit_hash=a.commit_hash,
            content=a.content,
        )
        for a in artifacts
    ]


def _node_config(envelope: Envelope) -> NodeConfig:
    node = envelope.node
    session = envelope.session
    rotate = session.rotate
    return NodeConfig(
        node_id=node.node_id,
        mode=node.mode,
        node_name=node.name,
        executor=node.executor,
        session=envelope.session_mode,
        session_source=node.session_source,
        session_name=session.name,
        session_model=session.model,
        session_effort=session.effort,
        session_harnesses=session.harnesses,
        session_rotate=RotatePolicyView(
            max_context_tokens=rotate.max_context_tokens,
            max_transcript_bytes=rotate.max_transcript_bytes,
            max_invocations=rotate.max_invocations,
        )
        if rotate is not None
        else None,
        session_compaction_window=session.compaction_window,
        judged_by=node.judged_by,
        checks=node.check_names(),
        checks_cwd=node.checks_cwd,
        checks_timeout=node.checks_timeout,
        time_limit_seconds=node.time_limit_seconds,
        produces=[ProducesEntry(name=p.name, kind=p.kind) for p in node.produces],
        retries_max=node.retries_max,
        nudges=node.nudges,
        acts_on_hub=node.acts_on_hub,
        choices=[
            EnvelopeChoice(name=c.name, description=c.description, requires_checks=c.requires_checks)
            for c in node.choices
        ],
    )
