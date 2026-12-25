"""``land`` against the in-memory forge double: each outcome its stages answer, the markers they record,
and — through the executor — the landing record a merge writes past the fence (component tier)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import httpx2
import pytest
from sqlalchemy import insert, select, update

from tests.support.acts import person
from tests.support.forge_auth import retire_secrets, token_authorization
from tests.support.github_double import GREEN, GitHubDouble, change, check, comparison
from tests.support.hub_node_artifacts import record_hub_asset
from tests.support.land_action_doubles import (
    _GADGET,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _SUBMITTED,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _WIDGET,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _forge,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _land,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _row,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _Sink,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
    _visit,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.land_action_doubles
)
from tests.support.scaffolding import (
    OP,
    HubHarness,
    RepositorySeed,
    build_hub,
    chunk_unit,
    emitted_events,
    hub_scoped,
    hub_store_connections,
    seed_work_item,
    stamp,
)
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.hub_event_types import HubEventType
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.delivery.actions.land import Land
from winter_fleet.hub.delivery.hub_node import HubNodeRouter
from winter_fleet.hub.domain.actions.declarations import GitCommits
from winter_fleet.hub.domain.actions.effects import (
    ActionEscalation,
    ForgeAuthReason,
    LandingRecord,
    MissingCapability,
    Pass,
)
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor, decide_close_enqueue
from winter_fleet.hub.domain.chunk.no_code import no_code_marker
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.terminal import terminal_under_lock
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import CredentialDraft
from winter_fleet.hub.domain.config.forges import (
    DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    DEFAULT_RETRY_DELAYS_SECONDS,
    FORGE_KIND_CAPABILITIES,
    ConfiguredForge,
    ForgeId,
    IReadForgeRepository,
)
from winter_fleet.hub.domain.config.repositories import (
    IReadRepositoryRecordRepository,
    RepositoryId,
    ResolvedRepository,
)
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal, ClassifiedRefusal, ForgeDiagnostic
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.forge.auth import ForgeAuthorization
from winter_fleet.hub.forge.internal.github_landing import GitHubLanding
from winter_fleet.hub.forge.landing import (
    Change,
    ChangeState,
    Check,
    CheckOutcome,
    CheckSource,
    CommitEvidence,
    CommitSummary,
    ComparisonStatus,
    FileChange,
    ForgeAuthRefused,
    ForgeNotFound,
    ForgeObject,
    ForgeRateLimited,
    ForgeRejected,
    ForgeUnavailable,
    LandingOptions,
    Mergeability,
    MergeMethod,
    RepositoryForge,
    Rerun,
    RerunOutcome,
    TreeEntry,
    Update,
    UpdateMethod,
    UpdateOutcome,
)
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.forge.registry import ForgeBinding, ForgeRegistry
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.chunk_artifacts_store import ChunkArtifactsStore

# --- the action, over a recording sink ----------------------------------------


def test_pending_landing_polls_use_only_conditional_forge_reads_after_the_first_pass() -> None:
    answers: list[tuple[httpx2.Request, int]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == f"/repos/{_WIDGET}/pulls":
            if request.url.params["state"] == "closed":
                body: object = []
            else:
                body = [_pending_pull()]
        elif path == f"/repos/{_WIDGET}/pulls/1":
            body = _pending_pull()
        elif path == f"/repos/{_WIDGET}/commits/{_SUBMITTED}/check-runs":
            body = {
                "total_count": 1,
                "check_runs": [{"id": 1, "name": "ci", "status": "in_progress", "conclusion": None}],
            }
        elif path == f"/repos/{_WIDGET}/commits/{_SUBMITTED}/status":
            body = {"state": "pending", "total_count": 0, "statuses": []}
        elif path == f"/repos/{_WIDGET}/compare/main...{_SUBMITTED}":
            body = {"status": "ahead", "ahead_by": 1, "behind_by": 0, "commits": [], "files": []}
        else:
            raise AssertionError(f"unexpected landing read: {request.url}")
        etag = f'"{request.url}"'
        if request.headers.get("if-none-match") == etag:
            answers.append((request, 304))
            return httpx2.Response(304)
        answers.append((request, 200))
        return httpx2.Response(200, json=body, headers={"ETag": etag})

    binding = ForgeBinding(
        kind="github",
        api_url="https://api.github.example",
        owner="acme",
        repo="widget",
        authorization=token_authorization(),
        write_lock=asyncio.Lock,
        dialect=rate_dialect("github"),
        learn=lambda _reading: None,
        attempt_timeout_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
        retry_delays_seconds=DEFAULT_RETRY_DELAYS_SECONDS,
    )
    forge = GitHubLanding(
        binding, clock=FixedClock(datetime(2026, 10, 23, tzinfo=UTC)), transport=httpx2.MockTransport(answer)
    )
    visit = _visit()
    sink = _Sink()
    forges = MappingProxyType(
        {RepositoryId("re_widget"): RepositoryForge(RepositoryId("re_widget"), forge, forge, forge, forge.OFFERED)}
    )

    async def polls() -> None:
        try:
            assert (await Land().take(visit, forges, sink)).choice == "pending"
            answers.clear()
            for _ in range(10):
                assert (await Land().take(visit, forges, sink)).choice == "pending"
        finally:
            forge.close()
            await asyncio.sleep(0)

    asyncio.run(polls())
    assert len(answers) == 60
    assert all(status == 304 and request.headers.get("if-none-match") for request, status in answers)
    lookups = [request for request, _ in answers if request.url.path.endswith("/pulls")]
    assert len([request for request in lookups if request.url.params["state"] == "closed"]) == 10
    assert all(request.url.params["head"] == "acme:feat/x" for request in lookups)


def _escalation_refused_at(token: str, refused: str) -> ActionEscalation:
    """The escalation a landing acting with ``token`` ends in when GitHub answers 403 at the route ending ``refused``."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path.endswith(refused):
            return httpx2.Response(
                403,
                json={"message": "Resource not accessible by personal access token"},
                headers={"X-GitHub-Request-Id": "ABCD:1234"},
            )
        if path == f"/repos/{_WIDGET}/pulls":
            return httpx2.Response(200, json=[] if request.url.params["state"] == "closed" else [_pending_pull()])
        if path == f"/repos/{_WIDGET}/pulls/1":
            return httpx2.Response(200, json=_pending_pull())
        if path == f"/repos/{_WIDGET}/compare/main...{_SUBMITTED}":
            return httpx2.Response(
                200, json={"status": "ahead", "ahead_by": 1, "behind_by": 0, "commits": [], "files": []}
            )
        raise AssertionError(f"unexpected landing read: {request.url}")

    binding = ForgeBinding(
        kind="github",
        api_url="https://api.github.example",
        owner="acme",
        repo="widget",
        authorization=token_authorization(token, credential="deploy"),
        write_lock=asyncio.Lock,
        dialect=rate_dialect("github"),
        learn=lambda _reading: None,
        attempt_timeout_seconds=DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
        retry_delays_seconds=DEFAULT_RETRY_DELAYS_SECONDS,
    )
    forge = GitHubLanding(
        binding, clock=FixedClock(datetime(2026, 10, 23, tzinfo=UTC)), transport=httpx2.MockTransport(answer)
    )
    forges = MappingProxyType(
        {RepositoryId("re_widget"): RepositoryForge(RepositoryId("re_widget"), forge, forge, forge, forge.OFFERED)}
    )

    async def take() -> Pass:
        try:
            return await Land().take(_visit(), forges, _Sink())
        finally:
            forge.close()
            await asyncio.sleep(0)

    escalation = asyncio.run(take()).escalation
    assert escalation is not None and escalation.auth is not None
    return escalation


def test_a_check_read_refused_for_a_fine_grained_token_escalates_token_unsupported_naming_the_credential() -> None:
    escalation = _escalation_refused_at("github_pat_fine", f"/commits/{_SUBMITTED}/check-runs")
    assert escalation.auth is not None
    assert escalation.auth.refusal is AuthRefusal.TOKEN_UNSUPPORTED
    diagnostic = escalation.auth.diagnostic
    assert (diagnostic.credential, diagnostic.binding, diagnostic.variant) == ("deploy", "github.token", "fine-grained")
    lines = escalation.detail.splitlines()
    assert lines[0].endswith("was refused: this kind of token cannot make the call.")
    assert lines[2] == (
        "Credential deploy (github.token, fine-grained). Use a classic token or a GitHub App, or a landing policy "
        "that does not need `checks.read`."
    )
    assert "github_pat_fine" not in escalation.detail


@pytest.mark.parametrize(
    ("token", "refused"),
    [
        ("ghp_classic", f"/commits/{_SUBMITTED}/check-runs"),
        ("github_pat_fine", f"/compare/main...{_SUBMITTED}"),
    ],
    ids=["classic-check-read", "fine-grained-compare"],
)
def test_any_other_refusal_of_a_token_is_a_missing_permission(token: str, refused: str) -> None:
    escalation = _escalation_refused_at(token, refused)
    assert escalation.auth is not None and escalation.auth.refusal is AuthRefusal.PERMISSION_MISSING


def _pending_pull() -> dict[str, object]:
    return {
        "number": 1,
        "state": "open",
        "mergeable_state": "blocked",
        "head": {"ref": "feat/x", "sha": _SUBMITTED},
        "base": {"ref": "main", "sha": "base"},
        "html_url": f"https://github.example/{_WIDGET}/pull/1",
    }


def test_a_clean_green_pr_merges_its_current_head_and_hands_over_the_landing() -> None:
    double = _forge()

    answer, sink = _land(double)

    assert answer.choice == "landed"
    ((_, merge),) = double.named("merge")
    assert (merge["expected_head"], merge["method"]) == (_SUBMITTED, MergeMethod.MERGE)
    assert sink.landings() == [LandingRecord(repository="re_widget", repo=_WIDGET, revision=f"merge-{_WIDGET}-1")]
    assert json.loads(sink.markers()[f"delivery-pr/{_WIDGET}/1"]) == {
        "repo": _WIDGET,
        "number": 1,
        "url": f"https://github.example/{_WIDGET}/pull/1",
    }


def test_the_pr_title_body_and_merge_message_carry_the_feature_and_its_work_items() -> None:
    double = _forge()
    visit = _visit(
        feature_title="Add the widget",
        work_items=({"label": "default:7", "reference": "acme/widget#7"}, {"label": "default:8", "reference": None}),
        public_url="https://board.example/",
    )

    _land(double, visit)

    ((_, opened),) = double.named("open_change")
    assert opened["title"] == "Add the widget"
    assert opened["body"] == (
        "Delivered by Winter Fleet.\n\nWork items:\n- Refs acme/widget#7\n- default:8\n\nChunk: ch_1\n\n"
        "Board: https://board.example/board/chunk/ch_1\n"
    )
    assert double.named("merge")[0][1]["message"] == "Add the widget\n\nRefs acme/widget#7\ndefault:8"


def test_without_a_feature_title_the_branch_and_the_land_string_stand_in_and_a_long_title_is_cut() -> None:
    double = _forge()
    _land(double)
    assert double.named("open_change")[0][1]["title"] == "feat/x"
    assert double.named("merge")[0][1]["message"] == f"blizzard: land {_WIDGET}"

    long = _forge()
    _land(long, _visit(feature_title="x" * 300))
    title = long.named("open_change")[0][1]["title"]
    assert len(title) == 256 and title.endswith("…")


def test_a_conflicting_pr_answers_conflict_without_merging() -> None:
    double = _forge(mergeability=Mergeability.CONFLICTING)
    answer, sink = _land(double)
    assert answer.choice == "conflict"
    assert double.named("merge") == [] and sink.landings() == []


def test_a_behind_pr_is_updated_from_its_base_on_its_head_and_waits() -> None:
    double = _forge(mergeability=Mergeability.BEHIND)
    answer, _ = _land(double)
    assert answer.choice == "pending"
    assert double.named("update_from_base")[0][1]["expected_head"] == _SUBMITTED
    assert double.named("merge") == []


def test_an_update_from_base_conflict_answers_conflict() -> None:
    double = _forge(mergeability=Mergeability.BEHIND, update=Update(UpdateOutcome.CONFLICT, UpdateMethod.MERGE))
    answer, _ = _land(double)
    assert answer.choice == "conflict"


@pytest.mark.parametrize(
    "refusal", [Update(UpdateOutcome.REFUSED, UpdateMethod.MERGE), ForgeNotFound(ForgeObject.CHANGE)]
)
def test_an_update_refused_or_of_a_change_the_forge_lost_waits(refusal: object) -> None:
    double = _forge(mergeability=Mergeability.BEHIND, replies={"update_from_base": [refusal]})
    answer, _ = _land(double)
    assert answer.choice == "pending"


@pytest.mark.parametrize("state", [Mergeability.BLOCKED, Mergeability.MERGEABLE])
def test_a_watched_head_with_checks_still_running_waits_and_records_no_findings(state: Mergeability) -> None:
    double = _forge(
        mergeability=state, checks={_SUBMITTED: (check(outcome=CheckOutcome.PENDING, detail="in_progress"),)}
    )
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("merge") == []
    assert "delivery-findings" not in sink.markers()


def test_a_landed_visit_records_each_check_with_its_conclusion() -> None:
    answer, sink = _land(_forge(checks={_SUBMITTED: (check("build"), check("docs", CheckOutcome.NEUTRAL, "skipped"))}))

    assert answer.choice == "landed"
    findings = sink.markers()["delivery-findings"]
    revision = sink.landings()[0].revision
    assert f"Landed at {revision}:" in findings
    assert "build: success" in findings and "docs: skipped" in findings
    assert "unfinished" not in findings
    assert f"{_WIDGET} landed at {revision}" in answer.log


def test_a_failure_lists_its_failing_check_first_and_marks_only_the_unconcluded_one() -> None:
    double = _forge(checks={_SUBMITTED: (check("lint"), _pending(), _failing()), "main": GREEN})

    answer, sink = _land(double)

    assert answer.choice == "failure"
    findings = sink.markers()["delivery-findings"]
    assert findings.index("build: failure") < findings.index("lint: success")
    assert "e2e: in_progress" in findings
    assert findings.count("unfinished when the visit ended") == 1


def test_a_repository_landed_by_an_earlier_pass_of_the_visit_is_named_from_its_marker() -> None:
    answer, sink = _land(_forge(_WIDGET), _visit(markers=(f"merged/{_WIDGET}",)))

    assert answer.choice == "landed"
    assert f"## {_WIDGET}\nLanded at x:\n  checks not read" in sink.markers()["delivery-findings"]
    assert f"{_WIDGET} landed at x" in answer.log


def test_an_escalated_visit_records_findings_even_with_no_check_read() -> None:
    double = _forge(replies={"branch_tip": [ForgeNotFound(ForgeObject.REPOSITORY)]})
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha="old", base="main", state=ChangeState.MERGED, merged_revision="m4"
    )

    answer, sink = _land(double)

    assert answer.escalation is not None
    assert "delivery-findings" in sink.markers()


def test_a_conflicted_visit_lists_the_checks_of_the_repository_beside_it() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].mergeability = Mergeability.CONFLICTING

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.choice == "conflict"
    assert "build: success" in sink.markers()["delivery-findings"]


def test_a_refused_findings_write_leaves_a_landing_answering_landed() -> None:
    answer, sink = _land(_forge(), sink=_Sink(refuse=("delivery-findings",)))

    assert answer.choice == "landed"
    assert sink.landings()
    assert any("delivery-findings write failed" in line for line in answer.log)


def test_a_refused_findings_write_fails_an_inherited_failure() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})

    answer, _ = _land(double, sink=_Sink(refuse=("delivery-findings",)), offered=_NO_RERUN)

    assert answer.choice == "failure"


def test_a_final_pass_that_waits_records_findings_marking_each_unconcluded_check() -> None:
    double = _forge(checks={_SUBMITTED: (check("lint"), _pending())})

    answer, sink = _land(double, replace(_visit(), final_pass=True))

    assert answer.choice == "pending"
    findings = sink.markers()["delivery-findings"]
    assert "lint: success" in findings
    assert "e2e: in_progress" in findings
    assert findings.count("unfinished when the visit ended") == 1


def test_a_final_pass_reads_the_checks_of_an_undecided_change_it_had_not_read() -> None:
    double = _forge(mergeability=Mergeability.PENDING)

    _, sink = _land(double, replace(_visit(), final_pass=True))

    findings = sink.markers()["delivery-findings"]
    assert "Cause: `merge-undecided`" in findings
    assert "build: success" in findings and "No check failed." in findings
    assert "Allowed merge methods:" in findings


def test_a_final_pass_whose_check_read_fails_says_no_check_state_was_read() -> None:
    double = _forge(mergeability=Mergeability.PENDING, checks={_SUBMITTED: None})

    _, sink = _land(double, replace(_visit(), final_pass=True))

    findings = sink.markers()["delivery-findings"]
    assert "checks not read" in findings
    assert f"No check state was read for: {_WIDGET}." in findings
    assert "No check failed." not in findings


def test_a_blocked_head_with_green_checks_merges() -> None:
    double = _forge(mergeability=Mergeability.BLOCKED)
    answer, _ = _land(double)
    assert answer.choice == "landed"


@pytest.mark.parametrize("state", [Mergeability.PENDING, Mergeability.DRAFT])
def test_an_undecided_or_draft_change_never_reads_checks_nor_writes_findings(state: Mergeability) -> None:
    double = _forge(mergeability=state)
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("checks") == []
    assert "delivery-findings" not in sink.markers()


def test_an_empty_check_list_waits_without_findings() -> None:
    double = _forge(checks={_SUBMITTED: ()})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert "delivery-findings" not in sink.markers()


@pytest.mark.parametrize(
    "refusal", [None, ForgeNotFound(ForgeObject.REVISION), ForgeRejected("Validation Failed")], ids=repr
)
def test_a_degraded_check_read_waits_rather_than_failing(refusal: Exception | None) -> None:
    double = _forge(checks={_SUBMITTED: None}) if refusal is None else _forge(replies={"checks": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert "delivery-findings" not in sink.markers()


def _failing(name: str = "build", detail: str = "failure", check_id: str = "1") -> Check:
    return check(name, CheckOutcome.FAILED, detail, id=check_id, details_url="https://ci/1")


def test_a_failing_check_answers_failure_and_writes_findings() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(detail="timed_out"),), "main": GREEN})
    answer, sink = _land(double)
    assert answer.choice == "failure"
    findings = sink.markers()["delivery-findings"]
    assert f"## {_WIDGET}#1" in findings
    assert "build: timed_out — https://ci/1" in findings
    assert "base branch: build is clean — this change broke CI" in findings
    assert double.named("merge") == []


def test_a_base_red_check_beside_an_own_failure_still_fails_and_names_both() -> None:
    double = _forge(
        checks={
            _SUBMITTED: (_failing("build"), _failing("lint", check_id="2")),
            "main": (_failing("lint", check_id="9"),),
        }
    )
    answer, sink = _land(double)
    assert answer.choice == "failure"
    findings = sink.markers()["delivery-findings"]
    assert "base branch: build is clean — this change broke CI" in findings
    assert "base branch: also failing lint — not this change" in findings
    assert double.named("rerun_check") == []


def test_a_degraded_base_read_charges_a_head_failure_to_the_chunk() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": None})
    answer, _ = _land(double)
    assert answer.choice == "failure"
    assert double.named("rerun_check") == []


def test_an_inherited_only_failure_is_re_run_once_and_waits() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("rerun_check") == [(_WIDGET, {"id": "1"})]
    assert sink.markers()[f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}"] == _SUBMITTED


@pytest.mark.parametrize(
    "refusal",
    [
        Rerun(RerunOutcome.REFUSED, "HTTP 403: Resource not accessible by personal access token"),
        ForgeNotFound(ForgeObject.CHECK),
        ForgeRejected("Resource not accessible"),
    ],
    ids=repr,
)
def test_a_refused_re_run_writes_no_rerun_marker_and_routes_failure(refusal: object) -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)}, replies={"rerun_check": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert not any(name.startswith("ci-rerun/") for name in sink.markers())
    assert "base branch: also failing build — not this change" in sink.markers()["delivery-findings"]
    assert any("re-run of build was refused" in line for line in answer.log)


def test_a_refused_re_run_logs_the_forges_status_and_message() -> None:
    refusal = Rerun(RerunOutcome.REFUSED, "HTTP 403: Resource not accessible by personal access token")
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)}, replies={"rerun_check": [refusal]})
    answer, _ = _land(double)
    assert any("HTTP 403: Resource not accessible by personal access token" in line for line in answer.log)


def test_a_re_run_refused_because_the_run_is_going_waits_without_a_marker_and_asks_again() -> None:
    going = Rerun(RerunOutcome.RUN_IN_PROGRESS, "HTTP 403: The workflow run containing this job is already running")
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)}, replies={"rerun_check": [going]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert not any(name.startswith("ci-rerun/") for name in sink.markers())
    assert any("already running" in line for line in answer.log)

    again, _ = _land(double)
    assert again.choice == "pending"
    assert double.named("rerun_check") == [(_WIDGET, {"id": "1"})] * 2


_NO_RERUN = frozenset(Capability) - {Capability.CHECKS_RERUN}


def _pending(name: str = "e2e", check_id: str = "2") -> Check:
    return check(name, CheckOutcome.PENDING, "in_progress", id=check_id)


def test_an_inherited_failure_waits_while_another_check_is_pending_and_asks_no_re_run() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(), _pending()), "main": (_failing(),)})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("rerun_check") == []
    assert not any(name.startswith("ci-rerun/") for name in sink.markers())


def test_a_re_run_check_red_again_waits_while_another_check_is_pending() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(), _pending()), "main": (_failing(),)})
    visit = _visit(markers=(f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}",))
    answer, _ = _land(double, visit)
    assert answer.choice == "pending"


def test_an_owned_failure_routes_failure_even_while_another_check_is_pending() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(), _pending()), "main": GREEN})
    answer, _ = _land(double)
    assert answer.choice == "failure"


def test_a_re_run_the_forge_did_not_answer_writes_no_marker_and_is_asked_again_next_pass() -> None:
    double = _forge(
        checks={_SUBMITTED: (_failing(),), "main": (_failing(),)}, replies={"rerun_check": [ForgeUnavailable("down")]}
    )
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert not any(name.startswith("ci-rerun/") for name in sink.markers())


def test_a_forge_that_cannot_re_run_checks_skips_the_re_run_and_answers_inherited_failure() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    answer, sink = _land(double, offered=frozenset(Capability) - {Capability.CHECKS_RERUN})
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == []
    assert "re-run" not in sink.markers()["delivery-findings"]
    assert not any("after a re-run" in line for line in answer.log)


def test_inherited_status_has_no_rerun_signature_even_with_a_same_named_check_run_marker() -> None:
    status = replace(_failing(), source=CheckSource.STATUS)
    double = _forge(checks={_SUBMITTED: (status,), "main": (status,)})
    visit = _visit(markers=(f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}",))
    answer, sink = _land(double, visit)
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == []
    findings = sink.markers()["delivery-findings"]
    assert "Inherited from the base (not this change):" in findings
    assert "build: failure — https://ci/1" in findings
    assert f"identity: repo {_WIDGET} · check build · head {_SUBMITTED}" in findings
    assert "re-run" not in findings and "signature" not in findings


def test_mixed_inherited_failures_only_report_the_recorded_check_run_signature() -> None:
    status = replace(_failing("external"), source=CheckSource.STATUS)
    build = _failing()
    double = _forge(checks={_SUBMITTED: (build, status), "main": (build, status)})
    signature = f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}"
    answer, sink = _land(double, _visit(markers=(signature,)))
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == []
    findings = sink.markers()["delivery-findings"]
    assert f"re-run signature: {signature}" in findings
    assert f"ci-rerun/{_WIDGET}/external/{_SUBMITTED}" not in findings


def test_a_re_run_check_still_red_answers_inherited_failure() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    visit = _visit(markers=(f"ci-rerun/{_WIDGET}/build/{_SUBMITTED}",))
    answer, sink = _land(double, visit)
    assert answer.choice == "inherited-failure"
    findings = sink.markers()["delivery-findings"]
    assert "Inherited from the base (not this change):" in findings
    assert f"signature: ci-rerun/{_WIDGET}/build/{_SUBMITTED}" in findings
    assert "base branch: main" in findings
    assert double.named("rerun_check") == []


def test_an_accepted_re_run_still_red_on_the_next_pass_answers_inherited_failure() -> None:
    double = _forge(checks={_SUBMITTED: (_failing(),), "main": (_failing(),)})
    first, sink = _land(double)
    assert first.choice == "pending"

    answer, _ = _land(double, _visit(markers=tuple(name for name in sink.markers() if name.startswith("ci-rerun/"))))
    assert answer.choice == "inherited-failure"
    assert double.named("rerun_check") == [(_WIDGET, {"id": "1"})]


def test_two_repos_one_failing_names_only_the_failing_one_and_merges_neither() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].checks = {_SUBMITTED: (_failing(),), "main": GREEN}
    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))
    assert answer.choice == "failure"
    findings = sink.markers()["delivery-findings"]
    assert findings.index(f"## {_GADGET}") < findings.index(f"## {_WIDGET}")
    assert double.named("merge") == []


def test_an_empty_commit_set_completes_with_no_code_even_when_the_graph_expects_commits() -> None:
    answer, _ = _land(GitHubDouble(), _visit(()))
    assert answer.choice == "landed"
    assert "no code to land" in answer.log[0]

    answer, _ = _land(GitHubDouble(), _visit((), expects=False))
    assert answer.choice == "landed"


def test_a_fully_marked_commit_set_lands_without_a_forge_call() -> None:
    double = _forge()
    answer, _ = _land(double, _visit(markers=(f"merged/{_WIDGET}",)))
    assert answer.choice == "landed"
    assert double.calls == []


def test_a_repo_landed_at_an_earlier_node_lands_without_a_forge_call() -> None:
    double = _forge()
    answer, _ = _land(double, _visit(earlier_node_markers=(f"merged/{_WIDGET}",)))
    assert answer.choice == "landed"
    assert double.calls == []


def test_a_blank_landing_marker_is_not_a_landing() -> None:
    double = _forge()
    visit = _visit(blank_markers=(f"merged/{_WIDGET}",))
    _land(double, visit)
    assert double.calls != [], "land goes to the forge for a repo whose only record is blank"
    assert visit.landed_repos() == frozenset()


def test_a_repo_landed_at_an_earlier_node_is_never_the_parked_watch() -> None:
    visit = _visit(earlier_node_markers=(f"merged/{_WIDGET}",))
    assert visit.landed_repos() == frozenset({_WIDGET})
    assert visit.watched_repo() is None


def test_a_base_held_submission_records_no_code_only_for_that_repo() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_WIDGET].compares = {
        ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
    }
    double.repos[_WIDGET].replies["open_change"] = [ForgeRejected("No commits between main and feat/x")]

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.choice == "landed"
    assert sink.landings() == [LandingRecord(repository="re_gadget", repo=_GADGET, revision=f"merge-{_GADGET}-1")]
    name, data = no_code_marker(
        {"repo": _WIDGET, "record": "re_widget", "base_branch": "main", "branch": "feat/x", "commit": _SUBMITTED}
    )
    assert sink.markers()[name] == data
    assert any("no code to land" in line for line in answer.log)
    assert [args["number"] for _, args in double.named("merge")] == [1]


def test_all_base_held_repositories_resolve_without_opening_a_pr() -> None:
    double = _forge(_WIDGET, _GADGET)
    for repo in (_WIDGET, _GADGET):
        double.repos[repo].compares = {
            ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
            ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
        }

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))
    assert answer.choice == "landed"
    assert len([name for name in sink.markers() if name.startswith("no-code/")]) == 2
    assert sink.landings() == []
    assert double.named("open_change") == [] and double.named("merge") == []


def test_a_preexisting_open_pr_whose_commit_the_base_now_holds_is_history() -> None:
    double = _forge()
    double.repos[_WIDGET].changes[7] = change(_WIDGET, 7, branch="feat/x", sha=_SUBMITTED, base="main")
    double.repos[_WIDGET].compares = {
        ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
    }
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert sink.landings() == []
    assert any(name.startswith("no-code/") for name in sink.markers())
    assert double.named("merge") == []


def test_a_no_code_marker_replays_only_for_its_exact_declaration() -> None:
    double = _forge()
    double.repos[_WIDGET].compares = {
        ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
    }
    double.repos[_WIDGET].replies["open_change"] = [ForgeRejected("No commits between main and feat/x")]
    visit = _visit()
    answer, sink = _land(double, visit)
    assert answer.choice == "landed"
    name, data = next((n, v) for n, v in sink.markers().items() if n.startswith("no-code/"))
    marked = _row(ArtifactKind.ASSET, name, data)
    replay = replace(visit, markers=(marked,), artifacts=(*visit.artifacts, marked))
    double.calls.clear()
    assert _land(double, replay)[0].choice == "landed"
    assert double.calls == []
    changed = replace(
        replay, git_commits=GitCommits.of([_row(ArtifactKind.GIT_COMMIT, "w0", f"feat/x:{'d' * 40}", repo=_WIDGET)])
    )
    answer, _ = _land(double, changed)
    assert answer.choice != "landed" or double.calls


def test_a_base_held_branch_without_proof_of_the_submitted_commit_waits() -> None:
    double = _forge(compares={("main", "feat/x"): comparison(ComparisonStatus.BEHIND)})
    double.repos[_WIDGET].replies["open_change"] = [ForgeRejected("No commits between main and feat/x")]
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []
    assert not any(name.startswith("no-code/") for name in sink.markers())


def test_a_missing_base_branch_writes_no_landing_and_waits() -> None:
    double = _forge(heads={}, compares={("main", "feat/x"): comparison(ComparisonStatus.IDENTICAL)}, base_tip=None)
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []


@pytest.mark.parametrize(
    "refusal", [ForgeNotFound(ForgeObject.REVISION), ForgeRejected("No common ancestor")], ids=repr
)
def test_a_refused_open_whose_base_comparison_is_refused_is_not_nothing_to_land(refusal: Exception) -> None:
    double = _forge(heads={}, replies={"compare": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []


def test_a_refused_open_adopts_the_open_change_someone_else_opened() -> None:
    double = _forge()
    raced = change(_WIDGET, 7, branch="feat/x", sha=_SUBMITTED, base="main")

    def opened_meanwhile(**_: object) -> Change:
        double.repos[_WIDGET].changes[7] = raced
        raise ForgeRejected("A pull request already exists")

    double.repos[_WIDGET].replies["open_change"] = [opened_meanwhile]
    answer, _ = _land(double)
    assert answer.choice == "landed"
    assert [args["number"] for _, args in double.named("merge")] == [7]


def test_a_refused_open_with_nothing_to_adopt_waits() -> None:
    double = _forge(heads={})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []


@pytest.mark.parametrize("refusal", [ForgeNotFound(ForgeObject.CHANGE), ForgeRejected("Server says no")], ids=repr)
def test_a_change_read_the_forge_refused_waits(refusal: Exception) -> None:
    double = _forge(replies={"change": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("merge") == [] and sink.landings() == []


@pytest.mark.parametrize("refusal", [ForgeRejected("read refused"), ForgeUnavailable("offline")], ids=repr)
def test_opened_change_is_recorded_before_a_failed_live_read(refusal: Exception) -> None:
    double = _forge(replies={"change": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert double.named("open_change")
    assert any(name.startswith("delivery-pr/") for name in sink.markers())


def test_a_merge_refused_whose_reread_finds_it_merged_lands_the_merged_revision() -> None:
    double = _forge(replies={"merge": [ForgeRejected("Base branch was modified")]})
    open_change = change(_WIDGET, 1, branch="feat/x", sha=_SUBMITTED, base="main", mergeability=Mergeability.MERGEABLE)
    merged = replace(open_change, state=ChangeState.MERGED, merged_revision="m1")
    double.repos[_WIDGET].replies["change"] = [open_change, merged]
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert sink.landings()[0].revision == "m1"


def test_a_merge_no_read_names_the_commit_of_writes_no_landing_and_waits() -> None:
    double = _forge(replies={"merge": [ForgeNotFound(ForgeObject.CHANGE)]})
    open_change = change(_WIDGET, 1, branch="feat/x", sha=_SUBMITTED, base="main", mergeability=Mergeability.MERGEABLE)
    double.repos[_WIDGET].replies["change"] = [open_change, replace(open_change, state=ChangeState.MERGED)]
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []


def test_a_merge_the_forge_refused_while_the_pr_stays_open_waits() -> None:
    double = _forge(replies={"merge": [ForgeRejected("Pull Request is not mergeable")]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []


def test_a_pr_merged_by_an_earlier_pass_is_recovered_without_a_second_pr_or_merge() -> None:
    double = _forge(replies={"merge": [ForgeRejected("Pull Request is not mergeable")]})
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha=_SUBMITTED, base="main", state=ChangeState.MERGED, merged_revision="m4"
    )
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert double.named("open_change") == []
    assert double.named("merge") == []
    assert sink.landings()[0].revision == "m4"


def test_a_merged_pr_recovers_without_reading_checks() -> None:
    double = _forge(checks={_SUBMITTED: None})
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET,
        4,
        branch="feat/x",
        sha=_SUBMITTED,
        base="main",
        state=ChangeState.MERGED,
        merged_revision="m4",
        mergeability=Mergeability.MERGEABLE,
    )
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert sink.landings()[0].revision == "m4"
    assert not double.named("checks") and not double.named("merge")


def test_a_merged_pr_with_no_landed_revision_waits_and_reads_no_checks() -> None:
    double = _forge(checks={_SUBMITTED: None})
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET,
        4,
        branch="feat/x",
        sha=_SUBMITTED,
        base="main",
        state=ChangeState.MERGED,
        merged_revision=None,
        mergeability=Mergeability.MERGEABLE,
    )
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert sink.landings() == []
    assert not double.named("checks") and not double.named("merge")


def test_a_stale_merged_pr_on_a_reused_branch_name_is_not_a_landing() -> None:
    double = _forge()
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha="old", base="main", state=ChangeState.MERGED, merged_revision="m4"
    )
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert [args["number"] for _, args in double.named("merge")] == [2]
    assert sink.landings()[0].revision == f"merge-{_WIDGET}-2"


def test_a_refused_merged_pr_lookup_waits_rather_than_opening_a_duplicate() -> None:
    double = _forge(replies={"changes": [ForgeRejected("Validation Failed")]})
    answer, _ = _land(double)
    assert answer.choice == "pending"
    assert double.named("open_change") == []


def test_a_forge_that_does_not_answer_a_merged_pr_lookup_waits() -> None:
    double = _forge(replies={"changes": [ForgeUnavailable("connection refused")]})
    answer, _ = _land(double)
    assert answer.choice == "pending"
    assert double.named("open_change") == []


# --- the forge answers a person must settle -----------------------------------


@pytest.mark.parametrize("call", ["changes", "open_change", "change", "update_from_base", "merge", "checks"])
def test_a_rejected_credential_on_any_call_but_a_re_run_escalates_forge_auth(call: str) -> None:
    double = _forge(
        mergeability=Mergeability.BEHIND if call == "update_from_base" else Mergeability.MERGEABLE,
        replies={call: [ForgeRejected(ForgeRejected.AUTH)]},
    )
    answer, sink = _land(double)
    assert answer.choice is None and answer.escalation is not None
    assert answer.escalation.cause is EscalationCause.FORGE_AUTH
    assert _WIDGET in answer.escalation.detail and "https://api.github.example" in answer.escalation.detail
    assert sink.landings() == []


_CHECKS_DIAGNOSTIC = ForgeDiagnostic(
    status=401,
    operation="checks",
    endpoint="GET /repos/{owner}/{repo}/commits/{ref}/check-runs",
    repository=_WIDGET,
    message="Bad credentials",
    documentation_url="https://docs.github.com/rest",
    request_id="ABCD:1234",
    accepted_permissions=None,
)


def _refused_checks() -> ForgeAuthRefused:
    return ForgeAuthRefused(ClassifiedRefusal(AuthRefusal.CREDENTIAL_INVALID, _CHECKS_DIAGNOSTIC))


def test_a_refused_check_read_escalates_forge_auth_with_the_forges_answer_and_never_merges() -> None:
    double = _forge(replies={"checks": [_refused_checks()]})
    answer, sink = _land(double)
    assert answer.choice is None and answer.escalation is not None
    escalation = answer.escalation
    assert escalation.cause is EscalationCause.FORGE_AUTH
    assert escalation.auth is not None
    assert escalation.auth.refusal is AuthRefusal.CREDENTIAL_INVALID
    assert escalation.auth.diagnostic == _CHECKS_DIAGNOSTIC
    lines = escalation.detail.splitlines()
    assert lines[0].startswith(f"{_WIDGET} on forge ")
    assert "the `checks` call (GET /repos/{owner}/{repo}/commits/{ref}/check-runs) was refused" in lines[0]
    assert lines[0].endswith("the token is wrong, expired, or revoked.")
    assert lines[1] == 'GitHub said: "Bad credentials" (HTTP 401, request ABCD:1234).'
    assert lines[2].startswith("The credential of repository ") and lines[2].endswith(
        "Replace the token, or check the App's installation."
    )
    assert "winter hub" not in escalation.detail
    assert double.named("merge") == [] and sink.landings() == []


def test_a_forge_auth_detail_leaves_out_a_request_id_the_forge_did_not_send() -> None:
    diagnostic = replace(_CHECKS_DIAGNOSTIC, request_id=None)
    refused = ForgeAuthRefused(ClassifiedRefusal(AuthRefusal.CREDENTIAL_INVALID, diagnostic))
    answer, _ = _land(_forge(replies={"checks": [refused]}))
    assert answer.escalation is not None
    assert 'GitHub said: "Bad credentials" (HTTP 401).' in answer.escalation.detail
    assert "None" not in answer.escalation.detail


def test_a_forge_auth_detail_naming_a_credential_ends_with_its_check_and_the_chunk_s_requeue() -> None:
    diagnostic = replace(_CHECKS_DIAGNOSTIC, credential="deploy", binding="github.token", variant="classic")
    refused = ForgeAuthRefused(ClassifiedRefusal(AuthRefusal.CREDENTIAL_INVALID, diagnostic))
    answer, _ = _land(_forge(replies={"checks": [refused]}))
    assert answer.escalation is not None
    lines = answer.escalation.detail.splitlines()
    assert lines[2].startswith("Credential deploy (github.token, classic).")
    assert lines[3:] == [
        "Then run:",
        "winter hub credential check deploy --repo re_widget --hub-url <hub>",
        "winter hub chunk requeue ch_1 --hub-url <hub>",
        "Set public_url in the hub configuration to fill in <hub>.",
    ]


@pytest.mark.parametrize("checks", [(), None], ids=["empty", "unreadable"])
def test_an_empty_or_unreadable_check_list_waits_and_never_merges(checks: tuple[Check, ...] | None) -> None:
    double = _forge(checks={_SUBMITTED: checks})
    answer, sink = _land(double)
    assert answer.choice == "pending" and answer.escalation is None
    assert double.named("merge") == [] and sink.landings() == []


def test_a_forge_auth_reason_goes_with_the_forge_auth_cause_and_only_it() -> None:
    reason = ForgeAuthReason(
        refusal=AuthRefusal.CREDENTIAL_INVALID,
        diagnostic=_CHECKS_DIAGNOSTIC,
        repository=RepositoryId("re_widget"),
        forge=ForgeId("frg_github"),
    )
    assert ActionEscalation(EscalationCause.FORGE_AUTH, "refused", auth=reason).auth is reason
    with pytest.raises(ValueError):
        ActionEscalation(EscalationCause.FORGE_CONFIG, "refused", auth=reason)


def test_a_repository_the_forge_does_not_know_at_branch_tip_escalates_forge_config() -> None:
    double = _forge(replies={"branch_tip": [ForgeNotFound(ForgeObject.REPOSITORY)]})
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha="old", base="main", state=ChangeState.MERGED, merged_revision="m4"
    )
    answer, _ = _land(double)
    assert answer.escalation is not None and answer.escalation.cause is EscalationCause.FORGE_CONFIG
    detail = answer.escalation.detail
    assert _WIDGET in detail and "https://api.github.example" in detail
    assert "does not exist, or cannot be seen with this credential" in detail


def test_a_rate_limited_head_gate_compare_waits_until_the_limit_lifts() -> None:
    resume_at = datetime(2026, 10, 24, 12, tzinfo=UTC)
    double = _forge(heads={"feat/x": "merge1"}, replies={"compare": [ForgeRateLimited(resume_at)]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert answer.next_poll_at is not None and answer.next_poll_at >= resume_at
    assert "delivery-findings" not in sink.markers()
    assert double.named("merge") == []


# --- the head gate ------------------------------------------------------------


def _commit(sha: str, *parents: str) -> CommitSummary:
    return CommitSummary(sha, parents)


def _history_visit(history: RepositoryHistory | str) -> Visit:
    visit = _visit()
    target = replace(visit.resolution.targets[0], history=history)
    return replace(visit, resolution=replace(visit.resolution, targets=(target,)))


@pytest.mark.parametrize(
    ("history", "commits", "cause"),
    [
        (RepositoryHistory.LINEAR, (_commit("m", "a", "b"),), "non-linear"),
        (RepositoryHistory.SINGLE_COMMIT, (_commit("a", "base"), _commit("b", "a")), "multi-commit"),
        (RepositoryHistory.SINGLE_COMMIT, (_commit("m", "a", "b"),), "non-linear"),
    ],
)
def test_history_conflicts_before_checks_or_update(
    history: RepositoryHistory, commits: tuple[CommitSummary, ...], cause: str
) -> None:
    double = _forge(
        mergeability=Mergeability.BEHIND,
        compares={("base-tip", _SUBMITTED): comparison(commits=commits)},
    )
    answer, sink = _land(double, _history_visit(history))
    assert answer.choice == "conflict"
    findings = sink.markers()["delivery-findings"]
    assert f"Cause: `{cause}`" in findings
    observed = f"{len(commits)} head-only commits" if cause == "multi-commit" else "1 merge commit"
    assert str(history) in findings and f"found {observed}" in findings
    assert "Allowed merge methods:" in findings
    assert not double.named("update_from_base")
    assert not double.named("checks")


def test_incomplete_history_waits_without_mutation() -> None:
    double = _forge(compares={("base-tip", _SUBMITTED): comparison(commits_truncated=True)})
    answer, _ = _land(double, _history_visit(RepositoryHistory.LINEAR))
    assert answer.choice == "pending"
    assert not double.named("merge")
    assert not double.named("update_from_base")


def test_unknown_history_waits_without_rewriting() -> None:
    double = _forge(mergeability=Mergeability.BEHIND)
    answer, _ = _land(double, _history_visit("future-policy"))
    assert answer.choice == "pending"
    assert not double.named("update_from_base") and not double.named("merge")


def test_history_violation_waits_if_actual_methods_cannot_be_read() -> None:
    double = _forge(
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "a", "b"),))},
        replies={"landing_options": [ForgeRejected("settings unavailable")]},
    )
    answer, _ = _land(double, _history_visit(RepositoryHistory.LINEAR))
    assert answer.choice == "pending"
    assert not double.named("merge") and not double.named("update_from_base")


@pytest.mark.parametrize(
    ("history", "expected"),
    [(RepositoryHistory.LINEAR, MergeMethod.REBASE), (RepositoryHistory.SINGLE_COMMIT, MergeMethod.SQUASH)],
)
def test_strict_history_lands_with_required_method(history: RepositoryHistory, expected: MergeMethod) -> None:
    double = _forge(
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "base"),))},
        replies={
            "landing_options": [
                LandingOptions((MergeMethod.MERGE, MergeMethod.SQUASH, MergeMethod.REBASE), UpdateMethod.MERGE)
            ]
        },
    )
    answer, _ = _land(double, _history_visit(history))
    assert answer.choice == "landed"
    assert [(call["method"], call["expected_head"]) for _, call in double.named("merge")] == [(expected, _SUBMITTED)]


@pytest.mark.parametrize("history", [RepositoryHistory.LINEAR, RepositoryHistory.SINGLE_COMMIT])
def test_strict_method_refusal_never_falls_back(history: RepositoryHistory) -> None:
    double = _forge(
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "base"),))},
        replies={"merge": [ForgeRejected(ForgeRejected.METHOD, "method disabled")]},
    )
    answer, sink = _land(double, _history_visit(history))
    expected = MergeMethod.REBASE if history is RepositoryHistory.LINEAR else MergeMethod.SQUASH
    assert answer.choice == "failure"
    assert "method-refused" in sink.markers()["delivery-findings"]
    assert [call["method"] for _, call in double.named("merge")] == [expected]


@pytest.mark.parametrize("history", [RepositoryHistory.LINEAR, RepositoryHistory.SINGLE_COMMIT])
def test_base_rewind_after_recheck_lands_required_shape(history: RepositoryHistory) -> None:
    # The checked base contains a merge commit; a rewind makes it head-only at landing.
    parents = {"old": (), "side": ("old",), "base-tip": ("old", "side"), _SUBMITTED: ("base-tip",)}
    landed: list[CommitSummary] = []
    double = _forge(compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "base-tip"),))})

    def merge(number: int, expected_head: str, method: MergeMethod, message: str) -> str:
        assert expected_head == _SUBMITTED
        double.repos[_WIDGET].base_tip = "old"
        exposed = [parents["base-tip"], parents[_SUBMITTED]]
        if method is MergeMethod.SQUASH:
            landed.append(_commit("squashed", "old"))
        elif method is MergeMethod.REBASE:
            landed.extend(_commit(f"rebased-{i}", "old") for i, _ in enumerate(exposed))
        else:
            landed.append(_commit("merged", "old", expected_head))
        return "landed"

    double.repos[_WIDGET].replies["merge"] = [merge]
    answer, _ = _land(double, _history_visit(history))
    assert answer.choice == "landed"
    assert landed and all(len(commit.parents) == 1 for commit in landed)
    if history is RepositoryHistory.SINGLE_COMMIT:
        assert len(landed) == 1
    else:
        assert len(landed) == 2


@pytest.mark.parametrize("behind", [False, True])
def test_strict_history_base_movement_waits_before_merge_or_update(behind: bool) -> None:
    double = _forge(
        mergeability=Mergeability.BEHIND if behind else Mergeability.MERGEABLE,
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "old"),))},
        replies={"branch_tip": ["base-tip", "rewound-base"]},
    )
    answer, sink = _land(double, _history_visit(RepositoryHistory.LINEAR))
    assert answer.choice == "pending"
    assert not double.named("merge") and not double.named("update_from_base")
    assert not any(name.startswith("rewrite-intent/") for name in sink.markers())


@pytest.mark.parametrize(
    ("history", "wrong", "required"),
    [
        (RepositoryHistory.LINEAR, MergeMethod.SQUASH, "rebase"),
        (RepositoryHistory.SINGLE_COMMIT, MergeMethod.REBASE, "squash"),
    ],
)
def test_strict_history_refuses_wrong_method_configuration(
    history: RepositoryHistory, wrong: MergeMethod, required: str
) -> None:
    double = _forge(
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "base"),))},
        replies={"landing_options": [LandingOptions((MergeMethod.MERGE, wrong), UpdateMethod.MERGE)]},
    )
    answer, _ = _land(double, _history_visit(history))
    assert answer.escalation is not None and answer.escalation.cause is EscalationCause.FORGE_CONFIG
    assert str(history) in answer.escalation.detail and required in answer.escalation.detail
    assert str(wrong) in answer.escalation.detail
    assert not double.named("merge")


@pytest.mark.parametrize("history", [RepositoryHistory.LINEAR, RepositoryHistory.SINGLE_COMMIT])
@pytest.mark.parametrize("empty", [False, True])
def test_strict_update_escalates_if_required_method_disabled_after_admission(
    history: RepositoryHistory, empty: bool
) -> None:
    required = MergeMethod.REBASE if history is RepositoryHistory.LINEAR else MergeMethod.SQUASH
    wrong = MergeMethod.SQUASH if history is RepositoryHistory.LINEAR else MergeMethod.REBASE
    double = _forge(
        mergeability=Mergeability.BEHIND,
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "old"),))},
        replies={
            "landing_options": [
                LandingOptions((required,), UpdateMethod.MERGE),
                LandingOptions(() if empty else (wrong,), UpdateMethod.MERGE),
            ]
        },
    )
    answer, sink = _land(double, _history_visit(history))
    assert answer.escalation is not None and answer.escalation.cause is EscalationCause.FORGE_CONFIG
    assert str(history) in answer.escalation.detail and str(required) in answer.escalation.detail
    assert ("none" if empty else str(wrong)) in answer.escalation.detail
    assert not double.named("update_from_base") and not double.named("merge")
    assert not any(name.startswith("rewrite-intent/") for name in sink.markers())


def test_strict_unrebaseable_uses_effective_method_but_reports_actual_options() -> None:
    double = _forge(
        rebaseable=False,
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "base"),))},
        replies={
            "landing_options": [
                LandingOptions((MergeMethod.MERGE, MergeMethod.SQUASH, MergeMethod.REBASE), UpdateMethod.MERGE)
            ]
        },
    )
    answer, sink = _land(double, _history_visit(RepositoryHistory.LINEAR))
    assert answer.choice == "conflict"
    assert "merge, squash, rebase" in sink.markers()["delivery-findings"]
    assert not double.named("merge")


def test_strict_behind_uses_rebase_with_durable_intent_even_if_native_update_is_merge() -> None:
    double = _forge(
        mergeability=Mergeability.BEHIND,
        compares={("base-tip", _SUBMITTED): comparison(commits=(_commit(_SUBMITTED, "old"),), merge_base="old")},
        replies={"landing_options": [LandingOptions((MergeMethod.MERGE, MergeMethod.REBASE), UpdateMethod.MERGE)]},
    )
    commits = {
        "old": CommitEvidence("old", "old-tree", (), "a", "a@x", "date", "old"),
        "base-tip": CommitEvidence("base-tip", "base-tree", ("old",), "b", "b@x", "date", "base"),
        _SUBMITTED: CommitEvidence(_SUBMITTED, "work-tree", ("old",), "a", "a@x", "date", "work"),
    }
    trees = {
        "old-tree": (),
        "base-tree": (TreeEntry("base", "100644", "blob", "base-blob"),),
        "work-tree": (TreeEntry("work", "100644", "blob", "work-blob"),),
    }

    def commit_evidence(revision: str) -> CommitEvidence:
        return commits[revision]

    def tree_evidence(revision: str) -> tuple[TreeEntry, ...]:
        return trees[revision]

    def blob_evidence(revision: str) -> bytes:
        return revision.encode()

    double.repos[_WIDGET].replies.update(
        {
            "commit_evidence": [commit_evidence],
            "tree_evidence": [tree_evidence],
            "blob_evidence": [blob_evidence],
        }
    )
    answer, sink = _land(double, _history_visit(RepositoryHistory.LINEAR))
    assert answer.choice == "pending"
    assert any(name.startswith("rewrite-intent/") for name in sink.markers())
    assert double.named("update_from_base")


def _file(name: str, blob: str) -> FileChange:
    return FileChange(
        path=name,
        previous_path=None,
        status="modified",
        blob=blob,
        patch="@@ -1 +1 @@\n-a\n+b",
        additions=1,
        deletions=1,
    )


def _advanced(double: GitHubDouble, repo: str, *, merged_files: tuple[FileChange, ...]) -> None:
    """``repo``'s head advanced past the submitted commit by one merge of the base tip ``b1``."""
    state = double.repos[repo]
    state.heads = {"feat/x": "merge1"}
    base_files = (_file("a.txt", "blob1"),)
    state.compares = {
        ("main", "b1"): comparison(ComparisonStatus.IDENTICAL),
        (_SUBMITTED, "b1"): comparison(files=base_files, merge_base="mb"),
        ("mb", _SUBMITTED): comparison(),
        (_SUBMITTED, "merge1"): comparison(commits=(_commit("merge1", _SUBMITTED, "b1"),), files=merged_files),
    }


def test_a_head_advanced_only_by_a_base_merge_lands_the_verified_head() -> None:
    double = _forge()
    _advanced(double, _WIDGET, merged_files=(_file("a.txt", "blob1"),))
    answer, _ = _land(double)
    assert answer.choice == "landed"
    assert double.named("merge")[0][1]["expected_head"] == "merge1"


def test_a_merge_adding_content_beyond_the_base_change_refuses_with_both_findings() -> None:
    double = _forge()
    _advanced(double, _WIDGET, merged_files=(_file("a.txt", "blob1"), _file("evil.txt", "x")))
    answer, sink = _land(double)
    assert answer.choice == "failure"
    markers = sink.markers()
    assert markers["delivery-findings"] == markers["delivery-findings/foreign-head"]
    assert "merge1 (adds content beyond the base branch's change)" in markers["delivery-findings"]
    assert double.writes() == ["open_change"]


def test_a_merge_whose_file_list_the_forge_cut_short_refuses() -> None:
    double = _forge()
    _advanced(double, _WIDGET, merged_files=(_file("a.txt", "blob1"),))
    state = double.repos[_WIDGET]
    state.compares[(_SUBMITTED, "merge1")] = replace(state.compares[(_SUBMITTED, "merge1")], files_truncated=True)
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert "merge1 (adds content beyond the base branch's change)" in sink.markers()["delivery-findings"]


def test_a_comparison_listing_fewer_commits_than_the_head_is_ahead_refuses_the_head_as_truncated() -> None:
    double = _forge(heads={"feat/x": "merge1"})
    double.repos[_WIDGET].compares = {
        (_SUBMITTED, "merge1"): comparison(commits=(_commit("merge1", _SUBMITTED, "b1"),), commits_truncated=True)
    }
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert f"the commit list between {_SUBMITTED} and merge1 is truncated" in sink.markers()["delivery-findings"]


def test_a_foreign_non_merge_commit_refuses_and_fires_nothing_in_a_behind_sibling() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_WIDGET].heads = {"feat/x": "foreign"}
    double.repos[_WIDGET].compares = {(_SUBMITTED, "foreign"): comparison(commits=(_commit("foreign", _SUBMITTED),))}
    double.repos[_GADGET].mergeability = Mergeability.BEHIND

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.choice == "failure"
    assert "foreign (not a merge of the base branch)" in sink.markers()["delivery-findings/foreign-head"]
    assert double.named("update_from_base") == [] and double.named("merge") == []


def test_a_merged_pr_whose_head_carries_a_foreign_commit_is_not_a_landing() -> None:
    double = _forge()
    double.repos[_WIDGET].heads = {"feat/x": "foreign"}
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha="foreign", base="main", state=ChangeState.MERGED, merged_revision="m4"
    )
    double.repos[_WIDGET].compares = {(_SUBMITTED, "foreign"): comparison(commits=(_commit("foreign", _SUBMITTED),))}
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert "foreign (not a merge of the base branch)" in sink.markers()["delivery-findings/foreign-head"]
    assert sink.landings() == []


def test_a_merged_pr_whose_head_only_merged_the_base_still_lands() -> None:
    double = _forge(replies={"merge": [ForgeRejected("Pull Request is not mergeable")]})
    _advanced(double, _WIDGET, merged_files=(_file("a.txt", "blob1"),))
    double.repos[_WIDGET].changes[4] = change(
        _WIDGET, 4, branch="feat/x", sha="merge1", base="main", state=ChangeState.MERGED, merged_revision="m4"
    )
    answer, sink = _land(double)
    assert answer.choice == "landed"
    assert sink.landings()[0].revision == "m4"


def test_a_head_that_no_longer_descends_from_the_submitted_commit_refuses() -> None:
    double = _forge(heads={"feat/x": "reset"}, compares={(_SUBMITTED, "reset"): comparison(ComparisonStatus.DIVERGED)})
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert "does not descend from the submitted commit" in sink.markers()["delivery-findings"]


@pytest.mark.parametrize(
    "refusal", [ForgeNotFound(ForgeObject.REVISION), ForgeRejected("No common ancestor")], ids=repr
)
def test_a_head_gate_compare_the_forge_refused_routes_the_head_as_foreign(refusal: Exception) -> None:
    double = _forge(heads={"feat/x": "merge1"}, replies={"compare": [refusal]})
    answer, sink = _land(double)
    assert answer.choice == "failure"
    assert f"the forge would not compare {_SUBMITTED}...merge1" in sink.markers()["delivery-findings/foreign-head"]


def test_a_head_gate_compare_the_forge_did_not_answer_waits_without_writing() -> None:
    double = _forge(heads={"feat/x": "merge1"}, replies={"compare": [ForgeUnavailable("HTTP 503")]})
    answer, sink = _land(double)
    assert answer.choice == "pending"
    assert answer.next_poll_at is None
    assert "delivery-findings" not in sink.markers()
    assert double.named("merge") == []


# --- what the sink answered ---------------------------------------------------


def test_a_fenced_landing_answers_failure_without_touching_the_next_repository() -> None:
    double = _forge(_WIDGET, _GADGET)
    answer, sink = _land(double, _visit((_WIDGET, _GADGET)), _Sink(fence_landings=True))
    assert answer.choice == "failure"
    assert [landing.repo for landing in sink.landings()] == [_WIDGET]
    assert [repo for repo, _ in double.named("merge")] == [_WIDGET]
    assert "no other repository is touched" in answer.log[-1]


def test_an_unrecorded_pr_marker_answers_failure_before_any_merge() -> None:
    double = _forge()
    answer, _ = _land(double, sink=_Sink(refuse=("delivery-pr/",)))
    assert answer.choice == "failure"
    assert double.named("merge") == []


def test_a_waiting_pass_writes_no_findings_to_be_refused() -> None:
    double = _forge(checks={_SUBMITTED: (check(outcome=CheckOutcome.PENDING, detail="queued"),)})
    answer, sink = _land(double, sink=_Sink(refuse=("delivery-findings",)))
    assert answer.choice == "pending"
    assert "delivery-findings" not in sink.markers()


# --- through the executor -----------------------------------------------------

_GRAPH = """
name: land-pass
entry: deliver
nodes:
  deliver:
    executor: hub
    action: land
    judgement:
      choices:
        landed: {description: landed., to: done}
        conflict: {description: conflict., to: done}
        inherited-failure: {description: inherited., to: done}
        failure: {description: failure., to: done}
"""

_REPOSITORIES = tuple(
    RepositorySeed(
        api_base=f"http://forge.{host}",
        owner="acme",
        repo=name,
        base_branch="main",
        secret_name="fixture-forge-token",
    )
    for name, host in (("widget", "one"), ("gadget", "one"))
)


def _hub(tmp_path: Path, double: GitHubDouble, repositories: tuple[RepositorySeed, ...] = _REPOSITORIES) -> HubHarness:
    return build_hub(tmp_path, repositories=repositories, forges=double.forges)


def _chunk(hub: HubHarness, *repos: str, forges: tuple[str | None, ...] = ()) -> str:
    minted = hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH})
    assert minted.status_code == 201, minted.text
    item = seed_work_item(
        hub_store_connections(hub.engine),
        graph_id=minted.json()["graph_id"],
        author=WorkItemAuthor.user("u_1"),
        at=hub.clock.now(),
    )
    chunk_id = f"ch_{item.ref}"
    with hub.engine.begin() as conn:
        for index, repo in enumerate(repos):
            conn.execute(
                insert(s.artifacts).values(
                    stamp(
                        s.artifacts,
                        artifact_id=f"ar_{chunk_id}_{index}",
                        chunk_id=chunk_id,
                        node_id="nd_build",
                        node_name="build",
                        epoch=0,
                        name=f"w{index}",
                        kind="git_commit",
                        data=f"feat/x:{_SUBMITTED}",
                        repo=repo,
                        forge=forges[index] if forges else None,
                        produced_at=hub.clock.now(),
                        seq=index + 1,
                    )
                )
            )
    hub.stand_at(chunk_id, "deliver")
    return chunk_id


def _take(hub: HubHarness, chunk_id: str) -> str | None:
    return hub.turn_outcome(chunk_id)


def _landed_rows(hub: HubHarness, chunk_id: str) -> list[tuple[str, str, str | None]]:
    table = s.delivery_repo_landed
    with hub.engine.begin() as conn:
        rows = conn.execute(
            hub_scoped(select(table.c.repo, table.c.commit_hash, table.c.repository_id)).where(
                table.c.chunk_id == chunk_id
            )
        ).all()
    return [tuple(row) for row in rows]


def _artifact(hub: HubHarness, chunk_id: str, name: str) -> str | None:
    return next(
        (a.data for a in hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id) if a.name == name),
        None,
    )


def _record_id(hub: HubHarness, repo: str) -> str:
    rows = hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=True)
    return next(str(r.repository_id) for r in rows if r.fields.repo == repo)


def test_land_lands_each_repository_through_its_own_handle_and_records_each_landing(tmp_path: Path) -> None:
    double = _forge(_WIDGET, _GADGET)
    hub = _hub(tmp_path, double)
    chunk_id = _chunk(hub, _WIDGET, _GADGET)

    assert _take(hub, chunk_id) == "landed"
    widget, gadget = _record_id(hub, "widget"), _record_id(hub, "gadget")
    assert sorted(_landed_rows(hub, chunk_id)) == sorted(
        [(_WIDGET, f"merge-{_WIDGET}-1", widget), (_GADGET, f"merge-{_GADGET}-1", gadget)]
    )
    assert _artifact(hub, chunk_id, f"merged/{_WIDGET}") == f"merge-{_WIDGET}-1"
    assert set(double.tokens) == {_WIDGET, _GADGET}


def test_a_chunk_stopped_while_land_merges_its_first_repository_keeps_that_landing_and_spares_the_second(
    tmp_path: Path,
) -> None:
    double = _forge(_WIDGET, _GADGET)
    hub = _hub(tmp_path, double)
    chunk_id = _chunk(hub, _WIDGET, _GADGET)

    def stop(_number: int) -> None:
        chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
        assert chunk is not None
        hub.default_adapter(StopService).stop(chunk, by=person("operator"))

    first = min(double.repos)  # both unranked, so they land in slug order
    double.repos[first].on_merge = stop

    assert _take(hub, chunk_id) == "failure"
    assert [repo for repo, _ in double.named("merge")] == [first]
    assert _artifact(hub, chunk_id, f"merged/{first}") == f"merge-{first}-1"
    assert _landed_rows(hub, chunk_id) == [(first, f"merge-{first}-1", _record_id(hub, first.partition("/")[2]))]


def test_one_owner_repo_held_for_two_records_fails_before_the_pass(tmp_path: Path) -> None:
    twins = (
        RepositorySeed(
            api_base="http://forge.one",
            owner="acme",
            repo="widget",
            base_branch="main",
            secret_name="fixture-forge-token",
        ),
        RepositorySeed(
            api_base="http://forge.two",
            owner="acme",
            repo="widget",
            base_branch="main",
            secret_name="fixture-forge-token",
        ),
    )
    double = _forge(_WIDGET)
    hub = _hub(tmp_path, double, twins)
    chunk_id = _chunk(
        hub, _WIDGET, _WIDGET, forges=("https://forge.one/acme/widget.git", "https://forge.two/acme/widget.git")
    )

    assert _take(hub, chunk_id) == "failure"  # refused at submit: it never holds a flow
    log = _artifact(hub, chunk_id, "hub-log.repository-ambiguous") or ""
    assert "resolves to two repository records" in log
    assert double.calls == [] and double.tokens == {}


def _event_kinds(hub: HubHarness) -> list[str]:
    logged = [json.loads(e["data"]) for e in emitted_events(hub) if e["event"] == HubEventType.EVENT_LOGGED]
    return [e["kind"] for e in logged]


def test_a_forge_lacking_what_land_requires_escalates_once_before_the_pass(tmp_path: Path) -> None:
    double = _forge(_WIDGET)
    narrower = frozenset(Capability) - {Capability.CHANGES_MERGE_MERGE}
    hub = build_hub(tmp_path, repositories=_REPOSITORIES, forges=double.forges_offering({"github": narrower}))
    chunk_id = _chunk(hub, _WIDGET)

    assert _take(hub, chunk_id) == "escalated"
    assert double.calls == []
    with hub.engine.begin() as conn:
        rows = conn.execute(hub_scoped(select(s.escalations).where(s.escalations.c.chunk_id == chunk_id))).all()
    assert [(row.epoch, row.cause) for row in rows] == [(2, "forge-capability-missing")]
    assert "changes.merge.merge" in rows[0].detail and "http://forge.one" in rows[0].detail
    log = _artifact(hub, chunk_id, "hub-log.forge-capability-missing") or ""
    assert "does not offer `changes.merge.merge`" in log

    # A second visit finds the chunk escalated and takes nothing.
    assert _take(hub, chunk_id) is None
    # One that raced the first past its read records the escalation as already written, and nothing beside it.
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    graph = hub.default_adapter(IReadGraphRepository).get(chunk.graph_id) if chunk is not None else None
    node = graph.node_by_name("deliver") if graph is not None else None
    assert chunk is not None and node is not None
    target = hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=True)[0]
    resolved = ResolvedRepository(
        forge_id=target.fields.forge_id,
        owner=target.fields.owner,
        base_branch=target.fields.base_branch,
        record=str(target.repository_id),
    )
    forge = hub.default_adapter(IReadForgeRepository).get(target.fields.forge_id)
    assert forge is not None
    hub.default_adapter(HubNodeRouter).escalate_capability_missing(
        chunk,
        node,
        resolved,
        MissingCapability(RepositoryId(resolved.record), (Capability.CHANGES_MERGE_MERGE,)),
        "repository widget does not offer `changes.merge.merge`, which `land` requires",
        forge=forge,
        epoch=1,
    )
    assert _event_kinds(hub).count("forge-capability-missing") == 1
    names = [a.name for a in hub.default_adapter(IReadChunkArtifactsRepository).load_artifacts(chunk_id)]
    assert names.count("hub-log.forge-capability-missing") == 1


def _act_with_fine_grained_credential(hub: HubHarness) -> None:
    """Point every repository at credential ``deploy``, a ``github.token`` over a fine-grained token declaring no
    variant; no verb writes ``credential_id`` yet."""
    authoring = hub.default_adapter(ConfigAuthoring)
    authoring.create_secret(SecretName.parse("deploy"), "github_pat_fine", OP)
    forge_id = hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=False)[0].fields.forge_id
    draft = CredentialDraft(
        slug="deploy", name=None, forge_id=forge_id, binding="github.token", secret_name="deploy", settings={}
    )
    credential = authoring.create_credential(draft, OP)
    with hub.engine.begin() as conn:
        conn.execute(hub_scoped(update(s.repositories).values(credential_id=credential.credential_id)))


def test_a_fine_grained_token_behind_merge_on_checks_lands_through_the_forge(tmp_path: Path) -> None:
    double = _forge(_WIDGET)
    hub = _hub(tmp_path, double)
    _act_with_fine_grained_credential(hub)
    chunk_id = _chunk(hub, _WIDGET)

    assert _take(hub, chunk_id) == "landed"
    assert double.named("merge") != []
    assert "forge-capability-missing" not in _event_kinds(hub)


def test_a_refused_credential_records_one_forge_auth_event_and_none_for_a_duplicate(tmp_path: Path) -> None:
    double = _forge(_WIDGET, replies={"checks": [_refused_checks()]})
    hub = _hub(tmp_path, double)
    chunk_id = _chunk(hub, _WIDGET)

    assert _take(hub, chunk_id) == "escalated"
    with hub.engine.begin() as conn:
        rows = conn.execute(
            hub_scoped(
                select(s.event_log.c.detail, s.event_log.c.message).where(
                    s.event_log.c.chunk_id == chunk_id, s.event_log.c.kind == "forge-auth-refused"
                )
            )
        ).all()
    assert len(rows) == 1
    detail = json.loads(rows[0].detail)
    record = next(
        r
        for r in hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=True)
        if r.fields.repo == "widget"
    )
    assert detail["chunk_id"] == chunk_id
    assert detail["repository_id"] == str(record.repository_id)
    assert detail["forge_id"] == str(record.fields.forge_id)
    assert detail["work_source_id"] is None
    assert detail["refusal"] == "credential-invalid"
    assert detail["diagnostic"]["request_id"] == "ABCD:1234"
    assert "Bad credentials" in rows[0].message

    # An escalation of the same visit, raced past the first, takes nothing and records nothing beside it.
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    graph = hub.default_adapter(IReadGraphRepository).get(chunk.graph_id) if chunk is not None else None
    node = graph.node_by_name("deliver") if graph is not None else None
    assert chunk is not None and node is not None
    reason = ForgeAuthReason(
        refusal=AuthRefusal.CREDENTIAL_INVALID,
        diagnostic=_CHECKS_DIAGNOSTIC,
        repository=record.repository_id,
        forge=record.fields.forge_id,
    )
    escalation = ActionEscalation(EscalationCause.FORGE_AUTH, "refused", auth=reason)
    assert not hub.default_adapter(HubNodeRouter).escalate_forge_auth(chunk, node, escalation, reason, epoch=1)
    assert _event_kinds(hub).count("forge-auth-refused") == 1


_DIVERGED_GROUP = (Capability.BRANCHES_MERGE, Capability.REFS_CREATE, Capability.REFS_DELETE)


def _fast_forward_repositories(*names: str) -> tuple[RepositorySeed, ...]:
    return tuple(
        replace(seed, landing_policy=LandingPolicy.FAST_FORWARD) for seed in _REPOSITORIES if seed.repo in names
    )


def _diverged_forge(*repos: str) -> GitHubDouble:
    double = _forge(*repos)
    for repo in repos:
        state = double.repo(repo)
        state.heads["main"] = "base-tip"
        state.base_tip = "base-tip"
        state.compares[("base-tip", _SUBMITTED)] = comparison(ComparisonStatus.DIVERGED)
    return double


def _event_log_rows(hub: HubHarness, chunk_id: str) -> list[str]:
    with hub.engine.begin() as conn:
        rows = conn.execute(hub_scoped(select(s.event_log.c.kind).where(s.event_log.c.chunk_id == chunk_id))).all()
    return sorted(row.kind for row in rows)


def _warnings(hub: HubHarness, chunk_id: str) -> list[dict[str, object]]:
    """The chunk's ``forge-capability-missing`` rows' payloads, each only when its event-logged frame was emitted."""
    frames = [json.loads(e["data"])["key"] for e in emitted_events(hub) if e["event"] == HubEventType.EVENT_LOGGED]
    with hub.engine.begin() as conn:
        rows = conn.execute(
            hub_scoped(
                select(s.event_log.c.id, s.event_log.c.detail, s.event_log.c.message).where(
                    s.event_log.c.chunk_id == chunk_id, s.event_log.c.kind == "forge-capability-missing"
                )
            )
        ).all()
    assert [f"event_log:{row.id}" for row in rows] == [f for f in frames if f.startswith("event_log:")][-len(rows) :]
    return [{**json.loads(row.detail), "message": row.message} for row in rows]


@pytest.mark.parametrize("omitted", _DIVERGED_GROUP, ids=str)
def test_a_diverged_fast_forward_missing_a_candidate_capability_announces_the_warning(
    tmp_path: Path, omitted: Capability
) -> None:
    double = _diverged_forge(_WIDGET)
    offered = frozenset(Capability) - {omitted}
    hub = build_hub(
        tmp_path,
        repositories=_fast_forward_repositories("widget"),
        forges=double.forges_offering({"github": offered}),
    )
    chunk_id = _chunk(hub, _WIDGET)

    assert _take(hub, chunk_id) == "escalated"
    assert double.writes() == []
    with hub.engine.begin() as conn:
        rows = conn.execute(hub_scoped(select(s.escalations).where(s.escalations.c.chunk_id == chunk_id))).all()
    assert [(row.epoch, row.cause) for row in rows] == [(2, "forge-capability-missing")]
    warnings = _warnings(hub, chunk_id)
    assert len(warnings) == 1
    assert warnings[0]["capability"] == str(omitted)
    assert warnings[0]["repository"] == _record_id(hub, "widget")
    assert warnings[0]["forge"] == "http://forge.one"
    log = _artifact(hub, chunk_id, "hub-log.forge-capability-missing") or ""
    assert str(omitted) in log and "http://forge.one" in log

    # A second visit finds the chunk escalated: no further warning.
    assert _take(hub, chunk_id) is None
    assert len(_warnings(hub, chunk_id)) == 1


def test_a_diverged_fast_forward_missing_several_capabilities_announces_the_first_once(tmp_path: Path) -> None:
    double = _diverged_forge(_WIDGET)
    offered = frozenset(Capability) - set(_DIVERGED_GROUP)
    hub = build_hub(
        tmp_path,
        repositories=_fast_forward_repositories("widget"),
        forges=double.forges_offering({"github": offered}),
    )
    chunk_id = _chunk(hub, _WIDGET)

    assert _take(hub, chunk_id) == "escalated"
    warnings = _warnings(hub, chunk_id)
    assert len(warnings) == 1
    assert warnings[0]["capability"] == str(_DIVERGED_GROUP[0])
    log = _artifact(hub, chunk_id, "hub-log.forge-capability-missing") or ""
    assert all(str(capability) in log for capability in _DIVERGED_GROUP)


def _deliver_node_id(hub: HubHarness, chunk_id: str) -> str:
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    graph = hub.default_adapter(IReadGraphRepository).get(chunk.graph_id) if chunk is not None else None
    node = graph.node_by_name("deliver") if graph is not None else None
    assert node is not None
    return node.node_id


def test_a_sibling_with_a_proven_recovered_landing_stays_durable_while_the_other_announces_its_capability_miss(
    tmp_path: Path,
) -> None:
    double = _diverged_forge(_WIDGET, _GADGET)
    gadget = double.repo(_GADGET)
    gadget.compares[(_SUBMITTED, "base-tip")] = comparison(ComparisonStatus.AHEAD)
    offered = frozenset(Capability) - {Capability.REFS_CREATE}
    hub = build_hub(
        tmp_path,
        repositories=_fast_forward_repositories("widget", "gadget"),
        forges=double.forges_offering({"github": offered}),
    )
    chunk_id = _chunk(hub, _WIDGET, _GADGET)
    record_hub_asset(
        hub,
        chunk_id,
        node_id=_deliver_node_id(hub, chunk_id),
        node_name="deliver",
        epoch=1,
        name=f"fast-forward-candidate/{_GADGET}/{_SUBMITTED}",
        content=_SUBMITTED,
    )

    assert _take(hub, chunk_id) == "escalated"
    warnings = _warnings(hub, chunk_id)
    assert len(warnings) == 1 and warnings[0]["repository"] == _record_id(hub, "widget")
    assert [row[0] for row in _landed_rows(hub, chunk_id)] == [_GADGET]
    assert double.writes() == []


def test_a_parked_watch_visit_reveals_and_checks_only_the_watched_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    double = _forge(_WIDGET, _GADGET)
    seeds = (
        replace(_REPOSITORIES[0], landing_policy=LandingPolicy.FAST_FORWARD, secret_name="other-forge-token"),
        replace(_REPOSITORIES[1], landing_policy=LandingPolicy.PARK),
    )
    offered = frozenset(Capability) - {Capability.REFS_ADVANCE}
    hub = build_hub(tmp_path, repositories=seeds, forges=double.forges_offering({"github": offered}))
    revealed: list[str] = []
    retire_secrets(
        monkeypatch,
        hub.default_adapter(ForgeRegistry).authorizations,
        lambda name: name == "other-forge-token",
        revealed,
    )
    chunk_id = _chunk(hub, _WIDGET, _GADGET)
    record_hub_asset(
        hub,
        chunk_id,
        node_id=_deliver_node_id(hub, chunk_id),
        node_name="deliver",
        epoch=1,
        name=f"delivery-pr/{_GADGET}/4",
        content="4",
    )
    before = _event_log_rows(hub, chunk_id)

    _take(hub, chunk_id)

    assert revealed and set(revealed) == {"fixture-forge-token"}
    assert _artifact(hub, chunk_id, "hub-log.repository-secret-unavailable") is None
    assert _artifact(hub, chunk_id, "hub-log.forge-capability-missing") is None
    assert _event_log_rows(hub, chunk_id) == before


# --- the landing record's write ------------------------------------------------


def test_a_landing_record_is_written_past_the_fence_once_and_answers_whether_it_would_have_refused(
    tmp_path: Path,
) -> None:
    hub = _hub(tmp_path, GitHubDouble())
    chunk_id = _chunk(hub, _WIDGET)
    artifacts = hub.default_adapter(IReadChunkArtifactsRepository)
    assert isinstance(artifacts, ChunkArtifactsStore)
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    assert len(chunk.work_refs) == 1
    work_ref = chunk.work_refs[0]
    close_decision = decide_close_enqueue(chunk.work_refs, lambda _: True)

    def record() -> bool:
        with chunk_unit(hub_store_connections(hub.engine), chunk_id) as unit:
            return artifacts.record_landing(
                chunk_id,
                node_id="nd_deliver",
                node_name="deliver",
                epoch=1,
                admission=EpochAdmission.AT_OR_ABOVE,
                terminal=terminal_under_lock(
                    hub.default_adapter(IReadChunkFactsRepository), chunk_id, transaction=unit
                ),
                repo=_WIDGET,
                revision="m1",
                repository_id="re_widget",
                at=hub.clock.now(),
                close_decision=close_decision,
                transaction=unit,
            ).refused

    hub.default_adapter(StopService).stop(chunk, by=person("operator"))

    assert record() is True
    assert record() is True
    assert _landed_rows(hub, chunk_id) == [(_WIDGET, "m1", "re_widget")]
    assert [a.data for a in artifacts.load_artifacts(chunk_id) if a.name == f"merged/{_WIDGET}"] == ["m1"]
    intents = [
        i for i in hub.default_adapter(IReadChunkDeliveryRepository).pending_close_intents() if i.chunk_id == chunk_id
    ]
    assert [i.ref for i in intents] == [work_ref]


def test_base_held_work_under_a_foreign_head_is_not_no_code() -> None:
    double = _forge()
    state = double.repos[_WIDGET]
    state.heads["feat/x"] = "foreign"
    state.compares = {
        ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
        (_SUBMITTED, "foreign"): comparison(ComparisonStatus.AHEAD, commits=(CommitSummary("foreign", (_SUBMITTED,)),)),
    }
    state.replies["open_change"] = [ForgeRejected("No commits between main and feat/x")]
    answer, sink = _land(double)
    assert answer.choice != "landed"
    assert not any(name.startswith("no-code/") for name in sink.markers())
    assert sink.landings() == []


def _moved_base(double: GitHubDouble, repo: str = _WIDGET) -> None:
    """``main`` holds the declared commit and has since taken an ordinary single-parent commit."""
    state = double.repos[repo]
    state.heads["main"] = "moved"
    state.compares = {
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
        (_SUBMITTED, "moved"): comparison(ComparisonStatus.AHEAD, commits=(CommitSummary("moved", (_SUBMITTED,)),)),
    }


def test_a_declaration_at_a_base_that_moved_on_is_no_code_without_opening_a_pr() -> None:
    double = _forge(_WIDGET, _GADGET)
    _moved_base(double)

    answer, sink = _land(double, _visit((_WIDGET, _GADGET), branches={_WIDGET: "main"}))
    assert answer.choice == "landed"
    assert [n for n in sink.markers() if n.startswith("no-code/")] != []
    assert all(repo != _WIDGET for repo, _ in double.named("open_change"))
    assert [args["number"] for _, args in double.named("merge")] == [1]


def test_a_declaration_at_a_base_that_does_not_hold_the_commit_is_not_no_code() -> None:
    double = _forge()
    state = double.repos[_WIDGET]
    state.heads["main"] = "moved"
    state.compares = {("main", _SUBMITTED): comparison(ComparisonStatus.DIVERGED)}
    state.replies["open_change"] = [ForgeRejected("No commits between main and main")]
    answer, sink = _land(double, _visit(branches={_WIDGET: "main"}))
    assert answer.choice != "landed"
    assert not any(name.startswith("no-code/") for name in sink.markers())


@pytest.mark.parametrize("tip", ["missing", "refused"])
def test_base_held_work_with_an_unreadable_branch_tip_is_not_no_code(tip: str) -> None:
    double = _forge()
    state = double.repos[_WIDGET]
    state.compares = {
        ("main", "feat/x"): comparison(ComparisonStatus.BEHIND),
        ("main", _SUBMITTED): comparison(ComparisonStatus.BEHIND),
    }
    if tip == "missing":
        state.heads.pop("feat/x", None)
    else:
        state.replies["branch_tip"] = [ForgeRejected("branch is gone")]
    state.replies["open_change"] = [ForgeRejected("No commits between main and feat/x")]
    answer, sink = _land(double)
    assert answer.choice != "landed"
    assert not any(name.startswith("no-code/") for name in sink.markers())
    assert sink.landings() == []


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
def test_empty_checks_grace_is_durable_and_opt_in_is_explicit(policy: LandingPolicy) -> None:
    double = _forge()
    double.repos[_WIDGET].checks[_SUBMITTED] = ()
    double.repos[_WIDGET].compares[("base-tip", _SUBMITTED)] = comparison()
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    first, sink = _land(double, visit)
    assert first.choice == "pending"
    name = f"empty-checks/re_widget/{_SUBMITTED}"
    marker = _row(ArtifactKind.ASSET, name, sink.markers()[name])
    later = replace(visit, markers=(marker,), now=visit.now + timedelta(minutes=10))
    answer, _ = _land(double, later)
    assert answer.escalation is not None
    assert answer.escalation.cause == EscalationCause.MISSING_CHECKS
    assert _SUBMITTED in answer.escalation.detail
    assert "strict (allow_no_ci=false)" in answer.escalation.detail
    assert "requeue to capture the new terms" in answer.escalation.detail
    assert not double.named("merge") and not double.named("advance_ref")

    opted = replace(target, allow_no_ci=True)
    allowed = replace(visit, resolution=replace(visit.resolution, targets=(opted,)))
    opted_double = _forge(checks={_SUBMITTED: ()}, compares={("base-tip", _SUBMITTED): comparison()})
    opted_double.repos[_WIDGET].heads["main"] = "base-tip"
    result, _ = _land(opted_double, allowed)
    assert result.choice == "landed"


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
def test_refused_empty_marker_never_progresses(policy: LandingPolicy) -> None:
    double = _forge(checks={_SUBMITTED: ()}, compares={("base-tip", _SUBMITTED): comparison()})
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    answer, _ = _land(double, visit, _Sink(refuse=("empty-checks/",)))
    assert answer.choice == "failure"
    assert not double.named("merge") and not double.named("advance_ref")


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
def test_empty_grace_only_escalates_on_a_current_empty_read(policy: LandingPolicy) -> None:
    double = _forge(checks={_SUBMITTED: ()}, compares={("base-tip", _SUBMITTED): comparison()})
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    _, sink = _land(double, visit)
    name = f"empty-checks/re_widget/{_SUBMITTED}"
    marker = _row(ArtifactKind.ASSET, name, sink.markers()[name])
    before = replace(visit, markers=(marker,), now=visit.now + timedelta(minutes=9, seconds=59))
    assert _land(double, before)[0].choice == "pending"
    expired = replace(before, now=visit.now + timedelta(minutes=10))
    double.repos[_WIDGET].checks[_SUBMITTED] = None
    assert _land(double, expired)[0].choice == "pending"
    double.repos[_WIDGET].checks[_SUBMITTED] = (check(outcome=CheckOutcome.PENDING),)
    assert _land(double, expired)[0].choice == "pending"
    double.repos[_WIDGET].checks[_SUBMITTED] = ()
    escalation = _land(double, expired)[0].escalation
    assert escalation is not None and escalation.cause == EscalationCause.MISSING_CHECKS


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
@pytest.mark.parametrize("grace", [None, 30], ids=["default", "set"])
def test_empty_checks_escalate_after_the_repositorys_no_ci_grace(policy: LandingPolicy, grace: int | None) -> None:
    double = _forge(checks={_SUBMITTED: ()}, compares={("base-tip", _SUBMITTED): comparison()})
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy, no_ci_grace_seconds=grace)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    _, sink = _land(double, visit)
    name = f"empty-checks/re_widget/{_SUBMITTED}"
    marker = _row(ArtifactKind.ASSET, name, sink.markers()[name])
    seconds = 600 if grace is None else grace
    before = replace(visit, markers=(marker,), now=visit.now + timedelta(seconds=seconds - 1))
    assert _land(double, before)[0].choice == "pending"
    escalation = _land(double, replace(before, now=visit.now + timedelta(seconds=seconds)))[0].escalation
    assert escalation is not None and escalation.cause == EscalationCause.MISSING_CHECKS
    assert f"after the {seconds}-second grace period (no_ci_grace_seconds)" in escalation.detail


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
def test_a_read_finding_checks_supersedes_the_empty_observation(policy: LandingPolicy) -> None:
    double = _forge(checks={_SUBMITTED: ()}, compares={("base-tip", _SUBMITTED): comparison()})
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    _, sink = _land(double, visit)
    name = f"empty-checks/re_widget/{_SUBMITTED}"
    marker = _row(ArtifactKind.ASSET, name, sink.markers()[name])
    double.repos[_WIDGET].checks[_SUBMITTED] = (check(outcome=CheckOutcome.PENDING),)

    answer, later = _land(double, replace(visit, markers=(marker,)))

    assert answer.choice == "pending"
    assert later.markers()[f"empty-checks-superseded/re_widget/{_SUBMITTED}"] == _SUBMITTED


def test_a_conflict_is_named_in_the_visit_s_findings() -> None:
    answer, sink = _land(_forge(mergeability=Mergeability.CONFLICTING))

    assert answer.choice == "conflict"
    assert "Conflict:" in sink.markers()["delivery-findings"]
    assert "is dirty (a real merge conflict)" in sink.markers()["delivery-findings"]


@pytest.mark.parametrize("appeared", [True, False])
def test_a_timeout_claims_no_check_appeared_only_when_none_did(tmp_path: Path, appeared: bool) -> None:
    double = _forge(_WIDGET, checks={_SUBMITTED: ()})
    hub = _hub(tmp_path, double)
    chunk_id = _chunk(hub, _WIDGET)
    _take(hub, chunk_id)
    if appeared:
        double.repos[_WIDGET].checks[_SUBMITTED] = (check(outcome=CheckOutcome.PENDING),)
        hub.clock.advance(timedelta(minutes=5))
        _take(hub, chunk_id)

    hub.clock.advance(timedelta(days=2))
    _take(hub, chunk_id)

    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    if appeared:
        assert [bounce["cause"] for bounce in detail["bounces"]] == ["poll-timeout"]
        findings = _artifact(hub, chunk_id, "delivery-findings") or ""
        assert "unfinished when the visit ended" in findings
        assert findings.startswith("The poll timed out after waiting 48h 5m.\nNo check failed.")
    else:
        assert detail["escalation"]["cause"] == "missing-checks"


@pytest.mark.parametrize("policy", [LandingPolicy.MERGE_ON_CHECKS, LandingPolicy.FAST_FORWARD])
def test_degraded_checks_do_not_land_even_with_no_ci_opt_in(policy: LandingPolicy) -> None:
    double = _forge(checks={_SUBMITTED: None}, compares={("base-tip", _SUBMITTED): comparison()})
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=policy, allow_no_ci=True)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))
    answer, sink = _land(double, visit)
    assert answer.choice == "pending"
    assert not any(name.startswith("empty-checks/") for name in sink.markers())
    assert not double.named("merge") and not double.named("advance_ref")


def test_an_app_installation_withholding_checks_read_escalates_naming_its_credential_and_no_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    double = _forge(_WIDGET)
    hub = _hub(tmp_path, double)
    chunk_id = _chunk(hub, _WIDGET)
    kind = FORGE_KIND_CAPABILITIES["github"]
    narrowed = kind - {Capability.CHECKS_READ}
    authorization = ForgeAuthorization(
        credential_id=CredentialId("cred_app"),
        credential_slug="app",
        binding="github.app-installation",
        variant=None,
        authority="app/12/installation/34",
        offered=narrowed,
        auth=httpx2.Auth(),
    )

    def offered(forge: ConfiguredForge, repository: RepositoryId | None = None) -> frozenset[Capability]:
        return kind if repository is None else narrowed

    def authorized(repository: RepositoryId) -> ForgeAuthorization:
        return authorization

    monkeypatch.setattr(hub.default_adapter(ForgeRegistry), "offered", offered)
    monkeypatch.setattr(hub.default_adapter(ForgeRegistry), "authorization", authorized)

    assert _take(hub, chunk_id) == "escalated"
    with hub.engine.begin() as conn:
        rows = conn.execute(hub_scoped(select(s.escalations).where(s.escalations.c.chunk_id == chunk_id))).all()
    assert "does not offer `checks.read` to credential app (github.app-installation), which" in rows[0].detail


def test_method_incompatibility_falls_back_at_the_same_checked_head() -> None:
    def landed(**_: object) -> str:
        return "landed-rebase"

    double = _forge(
        replies={
            "landing_options": [LandingOptions((MergeMethod.MERGE, MergeMethod.REBASE), UpdateMethod.MERGE)],
            "merge": [ForgeRejected(ForgeRejected.METHOD, "merge disabled by policy"), landed],
        }
    )
    answer, sink = _land(double)
    assert answer.choice == "landed"
    calls = [call for _, call in double.named("merge")]
    assert [call["method"] for call in calls] == [MergeMethod.MERGE, MergeMethod.REBASE]
    assert all(call["expected_head"] == _SUBMITTED for call in calls)
    assert sink.landings()[0].revision == "landed-rebase"


_REBASE_ONLY = LandingOptions((MergeMethod.REBASE,), UpdateMethod.REBASE)
_REBASE_AND_SQUASH = LandingOptions((MergeMethod.REBASE, MergeMethod.SQUASH), UpdateMethod.REBASE)


@pytest.mark.parametrize("options", [_REBASE_ONLY, _REBASE_AND_SQUASH], ids=["rebase-only", "rebase-and-squash"])
@pytest.mark.parametrize("mergeability", [Mergeability.MERGEABLE, Mergeability.BLOCKED, Mergeability.BEHIND])
def test_an_unrebaseable_head_in_a_rebase_landing_repository_bounces_at_once(
    options: LandingOptions, mergeability: Mergeability
) -> None:
    double = _forge(mergeability=mergeability, rebaseable=False, replies={"landing_options": [options]})

    answer, sink = _land(double)

    assert answer.choice == "conflict"
    assert not double.named("merge") and not double.named("update_from_base") and not double.named("checks")
    findings = sink.markers()["delivery-findings"]
    assert "unrebaseable:" in findings
    assert "acme/widget#" in findings and "https://github.example/" in findings
    assert f"Allowed merge methods: {options.describe()}" in findings


@pytest.mark.parametrize(
    ("options", "rebaseable"),
    [
        (LandingOptions((MergeMethod.MERGE, MergeMethod.REBASE), UpdateMethod.MERGE), False),
        (LandingOptions((MergeMethod.SQUASH,), UpdateMethod.REBASE), False),
        (_REBASE_ONLY, None),
        (_REBASE_ONLY, True),
    ],
    ids=["merge-commits-allowed", "squash-only", "rebaseable-unknown", "rebaseable"],
)
def test_a_head_the_landing_method_can_land_is_not_bounced(options: LandingOptions, rebaseable: bool | None) -> None:
    double = _forge(rebaseable=rebaseable, replies={"landing_options": [options]})

    answer, _ = _land(double)

    assert answer.choice == "landed"


def test_an_unreadable_settings_read_never_bounces_an_unrebaseable_head() -> None:
    double = _forge(rebaseable=False, replies={"landing_options": [ForgeUnavailable("server error")]})

    answer, sink = _land(double)

    assert answer.choice == "pending" and not sink.landings()


def test_a_merge_refused_as_unrebaseable_bounces_without_another_method() -> None:
    double = _forge(
        replies={
            "landing_options": [_REBASE_AND_SQUASH],
            "merge": [ForgeRejected(ForgeRejected.UNREBASEABLE, "This branch can't be rebased")],
        }
    )

    answer, sink = _land(double)

    assert answer.choice == "conflict" and answer.escalation is None
    assert [call["method"] for _, call in double.named("merge")] == [MergeMethod.REBASE]
    findings = sink.markers()["delivery-findings"]
    assert "unrebaseable:" in findings
    assert "Allowed merge methods: rebase, squash" in findings
    assert not sink.landings()


def test_a_merge_refused_as_unrebaseable_but_merged_meanwhile_lands() -> None:
    double = _forge(replies={"landing_options": [_REBASE_ONLY]})

    def raced(number: int, expected_head: str, **_: object) -> str:
        state = double.repos[_WIDGET]
        state.changes[number] = replace(
            state.changes[number], state=ChangeState.MERGED, merged_revision="raced", head_revision=expected_head
        )
        raise ForgeRejected(ForgeRejected.UNREBASEABLE, "This branch can't be rebased")

    double.repos[_WIDGET].replies["merge"] = [raced]

    answer, sink = _land(double)

    assert answer.choice == "landed"
    assert sink.landings()[0].revision == "raced"


@pytest.mark.parametrize(
    ("state", "choice"),
    [
        ({"mergeability": Mergeability.CONFLICTING}, "conflict"),
        (
            {
                "checks": {
                    _SUBMITTED: (check(outcome=CheckOutcome.FAILED, detail="failure", details_url="https://ci/1"),)
                }
            },
            "failure",
        ),
    ],
    ids=["dirty", "failed-checks"],
)
def test_a_bounce_s_findings_name_the_allowed_merge_methods(state: dict[str, object], choice: str) -> None:
    double = _forge(**state, replies={"landing_options": [_REBASE_ONLY]})

    answer, sink = _land(double)

    assert answer.choice == choice
    assert "Allowed merge methods: rebase" in sink.markers()["delivery-findings"]


def test_a_dirty_change_the_forge_reads_as_not_rebaseable_bounces_as_dirty() -> None:
    double = _forge(
        mergeability=Mergeability.CONFLICTING, rebaseable=False, replies={"landing_options": [_REBASE_ONLY]}
    )

    answer, sink = _land(double)

    assert answer.choice == "conflict"
    findings = sink.markers()["delivery-findings"]
    assert "is dirty (a real merge conflict)" in findings and "unrebaseable" not in findings


def test_a_foreign_head_s_findings_name_the_allowed_merge_methods() -> None:
    double = _forge(replies={"landing_options": [_REBASE_ONLY]})
    double.repos[_WIDGET].heads["feat/x"] = "f" * 40

    answer, sink = _land(double)

    assert answer.choice == "failure"
    assert "Allowed merge methods: rebase" in sink.markers()["delivery-findings/foreign-head"]


def test_a_merge_refused_as_unrebaseable_after_another_repository_landed_leaves_it_landed() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].replies.update(
        {
            "landing_options": [_REBASE_ONLY],
            "merge": [ForgeRejected(ForgeRejected.UNREBASEABLE, "This branch can't be rebased")],
        }
    )

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.choice == "conflict"
    assert [landing.repo for landing in sink.landings()] == [_WIDGET]
    assert "unrebaseable:" in sink.markers()["delivery-findings"]


def test_a_final_pass_s_findings_name_the_allowed_merge_methods() -> None:
    double = _forge(checks={_SUBMITTED: (_pending(),)}, replies={"landing_options": [_REBASE_ONLY]})

    _, sink = _land(double, replace(_visit(), final_pass=True))

    assert "Allowed merge methods: rebase" in sink.markers()["delivery-findings"]


@pytest.mark.parametrize("mergeability", [Mergeability.MERGEABLE, Mergeability.BEHIND])
def test_empty_allowed_methods_fail_without_attempting_a_merge(mergeability: Mergeability) -> None:
    double = _forge(mergeability=mergeability, replies={"landing_options": [LandingOptions((), UpdateMethod.REBASE)]})
    answer, sink = _land(double)
    assert answer.choice == "failure" and answer.escalation is None
    findings = sink.markers()["delivery-findings"]
    assert "Cause: `method-refused`" in findings and "allows no merge methods" in findings
    assert not double.named("merge") and not double.named("update_from_base") and not sink.landings()


@pytest.mark.parametrize("mergeability", [Mergeability.MERGEABLE, Mergeability.BEHIND])
def test_refused_settings_read_waits_without_treating_methods_as_exhausted(mergeability: Mergeability) -> None:
    double = _forge(mergeability=mergeability, replies={"landing_options": [ForgeRejected("settings unavailable")]})
    answer, sink = _land(double)
    assert answer.choice == "pending" and answer.escalation is None
    assert not double.named("merge") and not double.named("update_from_base") and not sink.landings()


def test_refused_update_waits_without_method_fallback() -> None:
    double = _forge(mergeability=Mergeability.BEHIND, replies={"update_from_base": [ForgeRejected("protected")]})
    answer, sink = _land(double)
    assert answer.choice == "pending" and answer.escalation is None
    assert not double.named("merge") and not sink.landings()


def test_uncertain_merge_at_a_different_head_does_not_record_a_landing() -> None:
    double = _forge(replies={"merge": [ForgeRejected("uncertain")]})
    opened = change(_WIDGET, 1, branch="feat/x", sha=_SUBMITTED, base="main", mergeability=Mergeability.MERGEABLE)
    double.repos[_WIDGET].replies["change"] = [
        opened,
        replace(opened, state=ChangeState.MERGED, head_revision="foreign", merged_revision="m1"),
    ]
    answer, sink = _land(double)
    assert answer.choice == "pending" and not sink.landings()


def test_rebase_intent_survives_response_loss_and_checks_the_rewritten_head() -> None:
    double = _forge(
        mergeability=Mergeability.BEHIND,
        replies={
            "landing_options": [LandingOptions((MergeMethod.REBASE,), UpdateMethod.REBASE)],
            "update_from_base": [ForgeUnavailable("response lost")],
        },
    )
    state = double.repos[_WIDGET]
    state.compares[("base-tip", _SUBMITTED)] = comparison(
        commits=(CommitSummary(_SUBMITTED, ("old",)),), merge_base="old"
    )
    commits = {
        "old": CommitEvidence("old", "old-tree", (), "a", "a@x", "date", "old"),
        "base-tip": CommitEvidence("base-tip", "base-tree", ("old",), "b", "b@x", "date", "base"),
        _SUBMITTED: CommitEvidence(_SUBMITTED, "work-tree", ("old",), "a", "a@x", "date", "work"),
        "rewritten": CommitEvidence("rewritten", "result-tree", ("base-tip",), "a", "a@x", "date", "work"),
        "base-two": CommitEvidence("base-two", "base-two-tree", ("base-tip",), "b", "b@x", "date", "base two"),
        "rewritten-two": CommitEvidence("rewritten-two", "result-two-tree", ("base-two",), "a", "a@x", "date", "work"),
        "foreign": CommitEvidence("foreign", "foreign-tree", ("base-tip",), "x", "x@x", "date", "foreign"),
        "reverted": CommitEvidence("reverted", "result-tree", ("foreign",), "a", "a@x", "date", "work"),
    }
    trees = {
        "old-tree": (),
        "base-tree": (TreeEntry("base", "100644", "blob", "base-blob"),),
        "work-tree": (TreeEntry("work", "100644", "blob", "work-blob"),),
        "result-tree": (
            TreeEntry("base", "100644", "blob", "base-blob"),
            TreeEntry("work", "100644", "blob", "work-blob"),
        ),
        "base-two-tree": (
            TreeEntry("base", "100644", "blob", "base-blob"),
            TreeEntry("upstream", "100644", "blob", "upstream-blob"),
        ),
        "result-two-tree": (
            TreeEntry("base", "100644", "blob", "base-blob"),
            TreeEntry("upstream", "100644", "blob", "upstream-blob"),
            TreeEntry("work", "100644", "blob", "work-blob"),
        ),
        "foreign-tree": (
            TreeEntry("base", "100644", "blob", "base-blob"),
            TreeEntry("evil", "100644", "blob", "evil-blob"),
        ),
    }

    def commit_evidence(revision: str) -> CommitEvidence:
        return commits[revision]

    def tree_evidence(revision: str) -> tuple[TreeEntry, ...]:
        return trees[revision]

    def blob_evidence(revision: str) -> bytes:
        return revision.encode()

    state.replies.update(
        {
            "commit_evidence": [commit_evidence],
            "tree_evidence": [tree_evidence],
            "blob_evidence": [blob_evidence],
        }
    )
    for call in ("commit_evidence", "tree_evidence"):
        original = state.replies[call]
        for refusal in (ForgeRejected("protected"), ForgeNotFound(ForgeObject.REVISION), ForgeUnavailable("offline")):
            state.replies[call] = [refusal]
            waiting, refused_sink = _land(double)
            assert waiting.choice == "pending" and not refused_sink.landings()
            assert not double.named("update_from_base")
            assert not any(name.startswith("rewrite-intent/") for name in refused_sink.markers())
        state.replies[call] = [ForgeRejected(ForgeRejected.AUTH)]
        refused, _ = _land(double)
        assert refused.escalation is not None and refused.escalation.cause is EscalationCause.FORGE_AUTH
        state.replies[call] = original
    first, sink = _land(double)
    assert first.choice == "pending"
    intent = next((name, data) for name, data in sink.markers().items() if name.startswith("rewrite-intent/"))
    assert double.named("update_from_base")
    state.heads["feat/x"] = "rewritten"
    state.mergeability = Mergeability.MERGEABLE
    marker = _row(ArtifactKind.ASSET, *intent)
    visit = replace(_visit(), markers=(marker,))

    for call in ("commit_evidence", "tree_evidence"):
        original = state.replies[call]
        for refusal in (ForgeRejected("protected"), ForgeNotFound(ForgeObject.REVISION), ForgeUnavailable("offline")):
            state.replies[call] = [refusal]
            waiting, refused_sink = _land(double, visit)
            assert waiting.choice == "pending" and not refused_sink.landings()
            assert not any("findings" in name for name in refused_sink.markers())
            assert not double.named("merge")
        state.replies[call] = [ForgeRejected(ForgeRejected.AUTH)]
        refused, _ = _land(double, visit)
        assert refused.escalation is not None and refused.escalation.cause is EscalationCause.FORGE_AUTH
        state.replies[call] = original

    # A foreign add followed by a revert has the same final tree, but not the committed chain.
    state.heads["feat/x"] = "reverted"
    rejected, rejected_sink = _land(double, visit)
    assert rejected.choice != "landed" and not rejected_sink.landings()
    assert not double.named("merge")

    # A result replayed onto a newer, uncommitted base is not retroactively authorized.
    state.heads["feat/x"] = "rewritten-two"
    rejected, rejected_sink = _land(double, visit)
    assert rejected.choice != "landed" and not rejected_sink.landings()
    assert not double.named("merge")

    # A later base advance can extend only the already proven rewrite.
    state.heads["feat/x"] = "rewritten"
    state.mergeability = Mergeability.BEHIND
    state.base_tip = "base-two"
    state.heads["main"] = "base-two"
    state.compares[("base-two", "rewritten")] = comparison(
        commits=(CommitSummary("rewritten", ("base-tip",)),), merge_base="base-tip"
    )
    pending, next_sink = _land(double, visit)
    assert pending.choice == "pending"
    next_intent = next((name, data) for name, data in next_sink.markers().items() if name.startswith("rewrite-intent/"))
    next_marker = _row(ArtifactKind.ASSET, *next_intent)
    state.heads["feat/x"] = "rewritten-two"
    state.mergeability = Mergeability.MERGEABLE
    visit = replace(_visit(), markers=(marker, next_marker))
    state.checks["rewritten-two"] = (_pending(),)
    waiting, waiting_sink = _land(double, visit)
    assert waiting.choice == "pending" and not waiting_sink.landings()
    assert not double.named("merge")
    state.checks["rewritten-two"] = GREEN
    second, landed = _land(double, visit)
    assert second.choice == "landed"
    assert landed.landings()
    assert double.named("merge")[-1][1]["expected_head"] == "rewritten-two"
    assert any(call[1].get("ref") == "rewritten-two" for call in double.named("checks"))

    # The recorded PR identity still locates a merged rewrite after the forge deletes its branch.
    del state.heads["feat/x"]
    pr_name = f"delivery-pr/{_WIDGET}/1"
    pr = _row(ArtifactKind.ASSET, pr_name, sink.markers()[pr_name])
    recovered, recovered_sink = _land(double, replace(_visit(), markers=(marker, next_marker, pr)))
    assert recovered.choice == "landed"
    assert recovered_sink.landings()[0].revision == landed.landings()[0].revision
    assert len(double.named("merge")) == 1
