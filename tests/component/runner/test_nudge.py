"""ADVANCE resumes a premature exit instead of judging it.

A real ADVANCE tick against a tmp store and virtual clock, proving a step exiting with a
required `produces:` name unattached is resumed, not judged, at most once per exited generation and
within the lease's frozen nudge budget."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, Unpack
from unittest.mock import Mock

import pytest
from sqlalchemy import insert

from blizzard.foundation.artifacts import ArtifactKind
from blizzard.foundation.clock import FixedClock
from blizzard.foundation.node_steps import ApplyOutcome
from blizzard.runner.harness.adapter import ResumeHandle, WorkerHandle, WorkerPreamble
from blizzard.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from blizzard.runner.harness.harness_set import HarnessAssemblyKey, HarnessSet, HarnessSets, WorkerInvocation
from blizzard.runner.harness.identity import SessionReference
from blizzard.runner.harness.overload import ProviderOverload
from blizzard.runner.harness.registry import HarnessBinding, HarnessRegistry
from blizzard.runner.harness.session_settings import SessionSettings
from blizzard.runner.harness.transcript import IHarnessTranscriptSource, TranscriptPosition
from blizzard.runner.harness.usage import UsageLimit, UsageSample
from blizzard.runner.leases.model import NewLease
from blizzard.runner.leases.worker_lease import WorkerLease
from blizzard.runner.loop.context import LoopContext
from blizzard.runner.loop.steps import Advance, Pull
from blizzard.runner.node_steps.envelope import ProducesSpec
from blizzard.runner.node_steps.submissions import ApplyReply
from blizzard.runner.operator.attachments import AttachmentService, AttachmentTooLate
from blizzard.runner.store import schema as runner_schema
from blizzard.runner.transcripts.transcript_pump import TranscriptPump
from blizzard.tools.invariants import runner_invariants
from tests.support.declaration_seeds import seed_attachment, seed_git_commit_declaration
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    CountingAttachmentStore,
    FakeArtifactChecker,
    FakeCheckRunner,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    FakeTranscriptSource,
    FakeWorktreeGit,
    SqlAlchemyRunnerStore,
    make_context,
    make_envelope,
    make_store,
    with_harness_sets,
)
from tests.support.runner_mint import new_mint

_NOW = datetime(2026, 7, 19, 12, 0, 0, tzinfo=UTC)


_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]


class _FakeHarnessFields(TypedDict, total=False):
    handle: WorkerHandle
    verdict: str | None
    assessment: str
    usage: UsageSample | None
    usage_by_kind: dict[str, UsageSample | None] | None
    transcript_usage: UsageSample | None
    observed_model: str | None
    transcript_source: IHarnessTranscriptSource | None
    judge_side_effect: Callable[[], None] | None
    judge_pid: int
    judge_pgid: int | None
    judge_process_start_time: str
    judge_output: str
    judge_output_usable: bool
    identity_failures: int
    resume_process_start_time: str
    usage_limit: UsageLimit | None
    usage_limit_from_call: int
    overload: ProviderOverload | None
    overload_from_call: int


class _AttachingOnResumeHarness(FakeHarness):
    """A :class:`FakeHarness` whose ``resume_with_message`` attaches on the worker's
    behalf, standing in for a worker that runs ``blizzard runner attach`` in response to
    the wake it was resumed with."""

    def __init__(
        self,
        *,
        store: SqlAlchemyRunnerStore,
        clock: FixedClock,
        lease_id: str,
        chunk_id: str,
        node_id: str,
        epoch: int,
        name: str,
        content: str,
        **kwargs: Unpack[_FakeHarnessFields],
    ) -> None:
        super().__init__(**kwargs)
        self._store = store
        self._clock = clock
        self._lease_id = lease_id
        self._chunk_id = chunk_id
        self._node_id = node_id
        self._epoch = epoch
        self._name = name
        self._content = content

    def resume_with_message(
        self,
        session_cwd: str,
        session_id: str,
        message: str,
        stdout_path: str = "",
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> ResumeHandle:
        resumed = super().resume_with_message(
            session_cwd,
            session_id,
            message,
            stdout_path,
            preamble=preamble,
            chunk_id=chunk_id,
            model=model,
            effort=effort,
            compaction_window=compaction_window,
            session_settings=session_settings,
        )
        seed_attachment(
            self._store,
            lease_id=self._lease_id,
            chunk_id=self._chunk_id,
            node_id=self._node_id,
            epoch=self._epoch,
            name=self._name,
            content=self._content,
            attached_at=self._clock.now(),
        )
        return resumed


class _DeclaringGitCommitOnResumeHarness(FakeHarness):
    """A :class:`FakeHarness` whose ``resume_with_message`` declares a git commit on the
    worker's behalf, standing in for a worker that pushes and declares in response to the
    wake."""

    def __init__(
        self,
        *,
        store: SqlAlchemyRunnerStore,
        clock: FixedClock,
        lease_id: str,
        chunk_id: str,
        node_id: str,
        epoch: int,
        repo: str,
        environment_id: str,
        branch: str,
        commit: str,
        **kwargs: Unpack[_FakeHarnessFields],
    ) -> None:
        super().__init__(**kwargs)
        self._store = store
        self._clock = clock
        self._lease_id = lease_id
        self._chunk_id = chunk_id
        self._node_id = node_id
        self._epoch = epoch
        self._repo = repo
        self._environment_id = environment_id
        self._branch = branch
        self._commit = commit

    def resume_with_message(
        self,
        session_cwd: str,
        session_id: str,
        message: str,
        stdout_path: str = "",
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings | None = None,
    ) -> ResumeHandle:
        resumed = super().resume_with_message(
            session_cwd,
            session_id,
            message,
            stdout_path,
            preamble=preamble,
            chunk_id=chunk_id,
            model=model,
            effort=effort,
            compaction_window=compaction_window,
            session_settings=session_settings,
        )
        seed_git_commit_declaration(
            self._store,
            lease_id=self._lease_id,
            chunk_id=self._chunk_id,
            node_id=self._node_id,
            epoch=self._epoch,
            environment_id=self._environment_id,
            repo=self._repo,
            branch=self._branch,
            commit=self._commit,
            declared_at=self._clock.now(),
        )
        return resumed


def _seed_exited_lease(
    store: SqlAlchemyRunnerStore,
    *,
    lease_id: str,
    chunk_id: str,
    node_id: str,
    epoch: int,
    resolved_model: str | None = None,
    resolved_effort: str | None = None,
    resolved_compaction_window: str | None = None,
    nudges: int | None = None,
) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=chunk_id,
                graph_id="gr_1",
                node_id=node_id,
                node_name="review",
                epoch=epoch,
                retries_max=2,
                resolved_model=resolved_model,
                resolved_effort=resolved_effort,
                resolved_compaction_window=resolved_compaction_window,
                nudges=nudges,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease_id,
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk_id, environment_id="e1", workdir="/ws/e1", bound_at=_NOW, workspace_id="ws1")


def test_unmet_produces_exit_resumes_instead_of_being_judged(tmp_path: Path) -> None:
    """Reconstructs the observed premature-exit shape: a clean exit with an
    unattached required `produces:` name is resumed, not judged — no verdict elicited, no
    attempt failed, no `checks:` run, retry count and epoch untouched."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"], checks=["pytest -m unit"]
    )
    check_runner = FakeCheckRunner()
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100),
        # The observed shape: the model ended its turn with no verdict ever elicited.
        verdict=None,
        assessment="",
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
        check_runner=check_runner,
        clock=clock,
    )

    Advance(ctx).run()

    assert harness.judged == [], "no verdict should be elicited on a resumed premature exit"
    assert len(harness.resumed) == 1, "the dormant session should be resumed exactly once"
    assert check_runner.calls == [], "checks must not run on an exit that is resumed, not judged"
    assert hub.completions == [], "nothing was judged, so nothing was buffered"
    assert store.nudged_generations("lease_r", 1) == [1]

    active = store.list_active_leases()
    assert len(active) == 1
    assert active[0].lease_id == "lease_r"
    assert active[0].epoch == 1, "no epoch bump — this is a resume, not a retry"
    assert active[0].session_id == "sess-a", "the same session, re-attached"

    _, _, resume_message = harness.resumed[0]
    assert "review-findings" in resume_message
    assert "blizzard runner artifact create --name review-findings" in resume_message
    # The resume must carry the per-lease identity — a preamble with a re-minted token —
    # or the attach it elicits cannot authenticate.
    preamble, chunk_id = harness.resumed_identity[0]
    assert preamble is not None and preamble.lease_id == "lease_r" and preamble.lease_token
    assert chunk_id == "ch_1"


@pytest.mark.parametrize("failure", [False, RuntimeError("unavailable")])
def test_nudge_continues_after_failed_drain_and_uses_retained_source_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool | Exception
) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
    )
    old_source = FakeTranscriptSource(tail_positions_by_session={"sess-a": TranscriptPosition("old-tail")})
    new_source = FakeTranscriptSource(tail_positions_by_session={"sess-a": TranscriptPosition("new-tail")})
    handle = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
    old_harness = FakeHarness(handle=handle, verdict=None, transcript_source=old_source)
    new_harness = FakeHarness(handle=handle, verdict=None, transcript_source=new_source)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=old_harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
        clock=FixedClock(_NOW),
    )
    old = Mock(spec=HarnessSet, health=None, registry=ctx.harnesses)
    registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=new_harness, transcript_source=new_source)}
    )
    new = Mock(spec=HarnessSet, health=None, registry=registry, versions=None)
    sets = HarnessSets(Mock(side_effect=[old, new]))
    sets.select(HarnessAssemblyKey((1,)))
    previous = WorkerInvocation("lease_r", 1)
    sets.retain(previous)
    sets.select(HarnessAssemblyKey((2,)))
    ctx = with_harness_sets(ctx, sets)

    def pump(_pump: TranscriptPump, lease_id: str, **kwargs: object) -> bool:
        assert sets.lookup(previous) is old
        assert kwargs.get("mark_incomplete", True)
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(TranscriptPump, "pump_lease", pump)

    Advance(ctx).run()
    assert store.nudged_generations("lease_r", 1) == [1]
    boundary = store.boundary("lease_r", 2, "nudge")
    assert boundary is not None and boundary.start_position == "old-tail"
    assert len(new_harness.resumed) == 1
    assert sets.find(previous) is None


def test_unmet_produces_resume_picks_up_the_attach_on_the_next_exit(tmp_path: Path) -> None:
    """A worker that attaches in response to the resume, then exits again, is judged
    normally on that second exit — completion assembly prefers the attached content over
    the assessment fallback."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(
        store,
        lease_id="lease_r",
        chunk_id="ch_1",
        node_id="nd_review",
        epoch=1,
        resolved_model="sonnet",
        resolved_effort="medium",
        resolved_compaction_window="150000",
    )

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = _AttachingOnResumeHarness(
        store=store,
        clock=clock,
        lease_id="lease_r",
        chunk_id="ch_1",
        node_id="nd_review",
        epoch=1,
        name="review-findings",
        content="attached after the resume",
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100),
        verdict="fail",
        assessment="the shared assessment",
    )
    harness.resolved_model = "opus"  # current default differs from the recorded session
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
        clock=clock,
    )

    Advance(ctx).run()  # first exit: unmet produces — resumed, not judged
    Advance(ctx).run()  # second exit: the attach landed — launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    assert len(harness.resumed) == 1, "exactly one resume — the attach closed the gap"
    assert harness.resume_models == ["sonnet"]
    assert harness.resume_efforts == ["medium"]
    assert harness.resume_compaction_windows == ["150000"]
    assert len(harness.judged) == 1, "exactly one verdict elicited, on the second exit"
    assert harness.judge_model_effort == [("sonnet", "medium")]
    assert harness.judge_compaction_windows == ["150000"]

    _, submission = hub.completions[0]
    by_name = {a.name: a for a in submission.artifacts}
    assert by_name["review-findings"].kind is ArtifactKind.ASSET
    assert by_name["review-findings"].content == "attached after the resume"
    assert by_name["review-findings"].attached is True


def test_unmet_produces_resume_picks_up_a_git_commit_declared_on_the_next_exit(tmp_path: Path) -> None:
    """The mirror of the asset-only test above, but for a `git_commit` spec: a worker's
    declaration in response to the resume must fold into the next exit's completion."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_build", epoch=1)

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        produces=[ProducesSpec(name="commit", kind=ArtifactKind.GIT_COMMIT)],
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = _DeclaringGitCommitOnResumeHarness(
        store=store,
        clock=clock,
        lease_id="lease_r",
        chunk_id="ch_1",
        node_id="nd_build",
        epoch=1,
        repo="toy-api",
        environment_id="e1",
        branch="feature/worker-declared",
        commit="deadbeef",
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
        clock=clock,
    )

    Advance(ctx).run()  # first exit: unmet produces — resumed, not judged
    Advance(ctx).run()  # second exit: the declaration landed — launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    assert len(harness.resumed) == 1
    assert len(harness.judged) == 1
    _, _, resume_message = harness.resumed[0]
    assert "commit" in resume_message and "git_commit" in resume_message
    assert "blizzard runner artifact commit" in resume_message

    _, submission = hub.completions[0]
    git_artifacts = [a for a in submission.artifacts if a.kind is ArtifactKind.GIT_COMMIT]
    assert len(git_artifacts) == 1, "the commit declared after the resume never reached the completion"
    assert git_artifacts[0].repo == "toy-api"
    assert git_artifacts[0].branch_name == "feature/worker-declared"
    assert git_artifacts[0].commit_hash == "deadbeef"
    # The `git_commit`-kind spec is satisfied by kind, never asset-collected by its own
    # spec name — no phantom `commit` ASSET should ride alongside it.
    assert [a for a in submission.artifacts if a.name == "commit"] == []
    assert not any(a.kind is ArtifactKind.ASSET for a in submission.artifacts)


def test_second_premature_exit_under_the_same_lease_and_epoch_falls_through_to_judge(tmp_path: Path) -> None:
    """Past a lease's legacy one-nudge budget, a still-stuck worker terminates: the second exit under
    the same `(lease, epoch)` with `produces:` still unmet is judged with the assessment fallback,
    rather than resumed a second time."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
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
        clock=clock,
    )

    Advance(ctx).run()  # first exit: resumed, cap spent
    Advance(ctx).run()  # second exit: still unmet, but the cap is spent — launches
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()

    assert len(harness.resumed) == 1, "the cap must not allow a second resume"
    assert len(harness.judged) == 1, "the second exit must fall through to a real verdict"

    _, submission = hub.completions[0]
    by_name = {a.name: a for a in submission.artifacts}
    assert by_name["review-findings"].content == "the shared assessment"
    assert by_name["review-findings"].attached is False


def test_resume_fact_already_set_skips_a_second_resume_attempt(tmp_path: Path) -> None:
    """The durable fact is honored across recovery too — the shape a crash between the
    fired-fact write and the resume leaves behind — resuming no second time and converging
    straight to a judged completion with the assessment fallback."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)
    # Simulate recovery from a crash at `nudge.after-fired-fact.before-resume`: the fact
    # is durable, the resume it guards may or may not have actually run.
    store.record_nudge_fired(lease_id="lease_r", epoch=1, exit_generation=1, at=_NOW)

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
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
        clock=clock,
    )

    Advance(ctx).run()  # launches the detached elicitation
    Advance(ctx).run()  # collects it — the fake pid reads dead by default
    Pull(ctx).run()  # the flusher delivers the buffered completion to the hub

    assert harness.resumed == [], "the fact already being set must suppress any resume attempt"
    assert len(harness.judged) == 1, "the exit must still be judged, not silently dropped"

    _, submission = hub.completions[0]
    by_name = {a.name: a for a in submission.artifacts}
    assert by_name["review-findings"].content == "the shared assessment"
    assert by_name["review-findings"].attached is False


def test_fully_attached_node_does_not_resume(tmp_path: Path) -> None:
    """A node whose every `produces` name is already attached (or git-covered) elicits no
    resume at all — the wake is a spawn primitive, not spent when nothing is missing."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    clock = FixedClock(_NOW)
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)
    seed_attachment(
        store,
        lease_id="lease_r",
        chunk_id="ch_1",
        node_id="nd_review",
        epoch=1,
        name="review-findings",
        content="already attached before judgement",
        attached_at=_NOW,
    )

    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
    )
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100),
        verdict="pass",
        assessment="the shared assessment",
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
        clock=clock,
    )
    attachments_store = CountingAttachmentStore(ctx.stores.attachments)
    ctx = replace(ctx, stores=replace(ctx.stores, attachments=attachments_store))

    Advance(ctx).run()  # launches the detached elicitation — the produces-coverage check runs here
    assert attachments_store.attachment_names_for_lease_calls == ["lease_r"]  # names only
    assert attachments_store.attachments_for_lease_calls == []  # no content read for this check

    Advance(ctx).run()  # collects it — the fake pid reads dead by default; `_judged` harvests assets
    Pull(ctx).run()

    assert harness.resumed == [], "a fully-attached node must not be resumed"
    assert len(harness.judged) == 1
    assert store.nudged_generations("lease_r", 1) == []
    # `_judged`'s asset harvest genuinely needs content — it still calls the full read.
    assert attachments_store.attachments_for_lease_calls == ["lease_r"]

    _, submission = hub.completions[0]
    by_name = {a.name: a for a in submission.artifacts}
    assert by_name["review-findings"].content == "already attached before judgement"
    assert by_name["review-findings"].attached is True


def test_an_attach_between_worker_exit_and_buffering_rides_the_completion_and_a_later_one_is_refused(
    tmp_path: Path,
) -> None:
    """The window closes at buffering, not at exit: content declared before the collect reaches the hub,
    and content declared after it is refused rather than recorded and dropped."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope("ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["note"])
    hub.apply_responses = [ApplyReply(outcome=ApplyOutcome.DONE)]
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100), verdict="pass"
    )
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=harness,
        probe=FakeProbe(),
        worktree_git=FakeWorktreeGit(),
        clock=FixedClock(_NOW),
    )
    service = AttachmentService(store, FixedClock(_NOW), store, store, stage_check=FakeArtifactChecker())
    lease = store.lease("lease_r")
    assert lease is not None
    worker = WorkerLease(lease=lease, active=True)

    service.attach(worker, name="note", content="first")  # covers `produces`, so the exit is judged
    Advance(ctx).run()  # the worker has exited; the elicitation is launched
    service.attach(worker, name="note", content="early")  # a correction, still before the outcome is buffered
    Advance(ctx).run()  # collects it -> judged -> buffered
    with pytest.raises(AttachmentTooLate):
        service.attach(worker, name="note", content="late")
    Pull(ctx).run()

    _, submission = hub.completions[0]
    assert {a.name: a.content for a in submission.artifacts}["note"] == "early"


def _never_attaching(
    store: SqlAlchemyRunnerStore, *, nudges: int | None, default_nudges: int = 1
) -> tuple[FakeHub, FakeHarness, LoopContext]:
    """A lease whose worker never submits its `produces:` name, under a runner whose nudge setting is
    ``default_nudges``."""
    _seed_exited_lease(store, lease_id="lease_r", chunk_id="ch_1", node_id="nd_review", epoch=1, nudges=nudges)
    hub = FakeHub()
    hub.envelopes["ch_1"] = make_envelope(
        "ch_1", "review", node_id="nd_review", choices=_CHOICES, produces=["review-findings"]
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
        clock=FixedClock(_NOW),
    )
    ctx = replace(ctx, config=replace(ctx.config, default_nudges=default_nudges))
    return hub, harness, ctx


@pytest.mark.parametrize("nudges", [0, 1, 2])
def test_a_still_unmet_exit_is_nudged_its_frozen_budget_then_judged(tmp_path: Path, nudges: int) -> None:
    """Each exited generation spends one nudge until the lease's frozen count runs out; the runner's
    current setting does not reach a lease already minted."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    hub, harness, ctx = _never_attaching(store, nudges=nudges, default_nudges=5)

    for _ in range(nudges + 2):  # one exit per nudge, the last exit's launch, then its collect
        Advance(ctx).run()
    Pull(ctx).run()

    assert len(harness.resumed) == nudges
    assert len(harness.judged) == 1
    assert store.nudged_generations("lease_r", 1) == list(range(1, nudges + 1))
    assert [b.content for b in hub.completions[0][1].artifacts if b.name == "review-findings"] == [
        "the shared assessment"
    ]
    assert runner_invariants(store.engine).run() == []


def test_recovery_past_the_fact_judges_the_same_exit_without_spending_again(tmp_path: Path) -> None:
    """A crash after the first fact and before its resume leaves the same generation exited: recovery
    judges it, with budget left, and records no second fact."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _, harness, ctx = _never_attaching(store, nudges=2)
    store.record_nudge_fired(lease_id="lease_r", epoch=1, exit_generation=1, at=_NOW)

    Advance(ctx).run()
    Advance(ctx).run()

    assert harness.resumed == []
    assert len(harness.judged) == 1
    assert store.nudged_generations("lease_r", 1) == [1]


def test_a_later_recorded_spawns_exit_spends_the_second_nudge(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _, harness, ctx = _never_attaching(store, nudges=2)
    store.record_nudge_fired(lease_id="lease_r", epoch=1, exit_generation=1, at=_NOW)
    store.record_spawn(
        "lease_r",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )

    Advance(ctx).run()

    assert len(harness.resumed) == 1
    assert store.nudged_generations("lease_r", 1) == [1, 2]


def test_a_fact_recorded_without_a_generation_suppresses_any_further_nudge(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _, harness, ctx = _never_attaching(store, nudges=2)
    with store.engine.begin() as conn:
        conn.execute(
            insert(runner_schema.nudge_facts).values(
                runner_id=FIXTURE_RUNNER_ID, lease_id="lease_r", epoch=1, nudged_at=_NOW
            )
        )

    Advance(ctx).run()
    Advance(ctx).run()

    assert harness.resumed == []
    assert len(harness.judged) == 1
    assert store.nudged_generations("lease_r", 1) == [None]
