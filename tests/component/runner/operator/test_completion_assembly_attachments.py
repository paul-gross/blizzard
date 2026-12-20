"""Completion assembly consumes durable attachments.

Component tier: a real ``blizzard runner attach`` round trip feeds a real ADVANCE tick,
proving the assembled completion against real internal collaborators end to end."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FakeArtifactChecker,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeWorktreeGit,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.runner_mint import new_mint
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import ApplyOutcome
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.loop.steps import Advance, Pull
from winter_fleet.runner.node_steps.submissions import ApplyReply
from winter_fleet.runner.operator.attachments import AttachmentService
from winter_fleet.runner.store.internal.lease_trace_facts_store import LeaseTraceFactsStore
from winter_fleet.runner.tracing.assembly import assemble_lease

_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)
_TOKEN = "the-lease-token"
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


def test_advance_prefers_a_real_attachment_and_falls_back_for_the_rest(tmp_path: Path) -> None:
    """A multi-asset node: one `produces` name attached via the real runner API, the
    other not — the assembled completion must carry each distinctly (#90), not alias
    both to the shared assessment."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    config = RunnerConfig(root=tmp_path, db_url=f"sqlite:///{tmp_path / 'runner.db'}")
    attachments = AttachmentService(store, FixedClock(_NOW), store, store, stage_check=FakeArtifactChecker())
    app = create_runner_app(
        config,
        store=store,
        services={AttachmentService: attachments},
    )

    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_r",
                chunk_id="ch_1",
                graph_id="gr_1",
                node_id="nd_review",
                node_name="review",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_lease_token("lease_r", TokenHash(_TOKEN).hex, _NOW)
    route_token = "route-token-secret-for-assembly"
    store.set_route_token("ch_1", token=route_token, at=_NOW)
    store.record_spawn(
        "lease_r",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")

    # `review-diary` is left un-attached to prove the fallback still fires.
    with runner_client(app) as client:
        resp = client.post(
            "/api/leases/lease_r/attachments",
            json={"name": "review-findings", "content": "the real findings"},
            headers={"X-Blizzard-Lease-Token": _TOKEN},
        )
    assert resp.status_code == 200, resp.text

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1",
        "review",
        node_id="nd_review",
        choices=_CHOICES,
        produces=["review-findings", "review-diary"],
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100),
        verdict="fail",
        assessment="the shared assessment",
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
    )

    # `review-diary` stays unattached, so the first exit resumes rather than judges;
    # the second, past the one-resume cap, falls through to judgement — launching
    # the detached elicitation; the third collects it.
    Advance(ctx).run()
    Advance(ctx).run()
    Advance(ctx).run()
    Pull(ctx).run()

    _, submission = hub.completions[0]
    by_name = {a.name: a for a in submission.artifacts}

    assert by_name["review-findings"].kind is ArtifactKind.ASSET
    assert by_name["review-findings"].content == "the real findings"
    assert by_name["review-findings"].attached is True

    assert by_name["review-diary"].kind is ArtifactKind.ASSET
    assert by_name["review-diary"].content == "the shared assessment"
    assert by_name["review-diary"].attached is False

    # The exact #90 aliasing bug: the two produced names must not read back the same
    # content just because only one was ever explicitly attached.
    assert by_name["review-findings"].content != by_name["review-diary"].content
    facts = LeaseTraceFactsStore(store.connections).lease_trace_facts("lease_r")
    assert facts is not None
    spans = assemble_lease(facts)
    assert spans
    assert route_token not in repr(spans)
    assert route_token not in repr(submission.artifacts)
