"""``GitHubLanding`` against a recorded ``httpx2`` transport: every GitHub state and conclusion mapped to its seam word,
every answer classified into the seam's failures, the 404 repository probe and its memo, the retry schedule, and the
credential's write lock (unit tier)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from blizzard.hub.domain.config.forges import DEFAULT_ATTEMPT_TIMEOUT_SECONDS, FORGE_KIND_CAPABILITIES
from blizzard.hub.domain.kernel.forge_refusals import AuthRefusal
from blizzard.hub.forge.internal.github_landing import GitHubLanding
from blizzard.hub.forge.landing import (
    BranchRule,
    BranchRules,
    ChangeListing,
    ChangeState,
    CheckOutcome,
    CommitPresence,
    ComparisonStatus,
    ForgeAuthRefused,
    ForgeNotFound,
    ForgeObject,
    ForgeRateLimited,
    ForgeRejected,
    ForgeUnavailable,
    Mergeability,
    MergeMethod,
    Rerun,
    RerunOutcome,
    UpdateMethod,
    UpdateOutcome,
)
from tests.support.github_landing_harness import (
    _NOW,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.github_landing_harness
    REPO,
    Harness,
    _Answer,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.github_landing_harness
    pull,
    reply,
    workflow_run,
)

_PRESENT = {("GET", REPO): [reply(200, {"full_name": "acme/widget"})]}
_ABSENT = {("GET", REPO): [reply(404, {"message": "Not Found"})]}


def test_the_offered_constant_is_the_github_kinds_capabilities() -> None:
    assert FORGE_KIND_CAPABILITIES["github"] == GitHubLanding.OFFERED


# The vocabulary


@pytest.mark.parametrize(
    ("mergeable_state", "mergeability"),
    [
        ("clean", Mergeability.MERGEABLE),
        ("unstable", Mergeability.MERGEABLE),
        ("blocked", Mergeability.BLOCKED),
        ("behind", Mergeability.BEHIND),
        ("dirty", Mergeability.CONFLICTING),
        ("draft", Mergeability.DRAFT),
        ("has_hooks", Mergeability.PENDING),
        ("unknown", Mergeability.PENDING),
        ("a-state-github-adds-later", Mergeability.PENDING),
        (None, Mergeability.PENDING),
    ],
)
def test_a_mergeable_state_maps_to_its_seam_word(mergeable_state: Any, mergeability: Mergeability) -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull(mergeable_state=mergeable_state))]})

    change = harness.run(lambda forge: forge.change(7))

    assert change.mergeability is mergeability


@pytest.mark.parametrize(
    ("extra", "rebaseable"),
    [({"rebaseable": True}, True), ({"rebaseable": False}, False), ({"rebaseable": None}, None), ({}, None)],
    ids=["true", "false", "null", "absent"],
)
def test_rebaseable_reads_as_the_forge_said_or_unknown(extra: dict[str, Any], rebaseable: bool | None) -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull(**extra))]})

    change = harness.run(lambda forge: forge.change(7))

    assert change.rebaseable is rebaseable


def test_a_pull_request_reads_as_a_change() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull())]})

    change = harness.run(lambda forge: forge.change(7))

    assert (change.number, change.head, change.head_revision, change.base, change.base_revision) == (
        7,
        "feat",
        "h1",
        "main",
        "b1",
    )
    assert change.state is ChangeState.OPEN
    assert change.web_url == "https://github.com/acme/widget/pull/7"
    assert change.merged_revision is None


@pytest.mark.parametrize(
    ("merged_at", "state", "merged_revision"),
    [("2026-10-04T11:00:00Z", ChangeState.MERGED, "m1"), (None, ChangeState.CLOSED, None)],
    ids=["merged", "closed"],
)
def test_a_closed_pull_request_is_merged_only_with_merged_at(
    merged_at: str | None, state: ChangeState, merged_revision: str | None
) -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull(state="closed", merged_at=merged_at))]})

    change = harness.run(lambda forge: forge.change(7))

    assert (change.state, change.merged_revision) == (state, merged_revision)


@pytest.mark.parametrize(
    ("run", "outcome"),
    [
        (workflow_run("completed", "success"), CheckOutcome.PASSED),
        (workflow_run("completed", "neutral"), CheckOutcome.NEUTRAL),
        (workflow_run("completed", "skipped"), CheckOutcome.NEUTRAL),
        (workflow_run("completed", "failure"), CheckOutcome.FAILED),
        (workflow_run("completed", "timed_out"), CheckOutcome.FAILED),
        (workflow_run("completed", "action_required"), CheckOutcome.FAILED),
        (workflow_run("completed", "cancelled"), CheckOutcome.PENDING),
        (workflow_run("completed", "stale"), CheckOutcome.PENDING),
        (workflow_run("completed", "startup_failure"), CheckOutcome.PENDING),
        (workflow_run("completed", "a-conclusion-github-adds-later"), CheckOutcome.PENDING),
        (workflow_run("completed", None), CheckOutcome.PENDING),
        ({"id": 11, "name": "build", "status": "completed"}, CheckOutcome.PENDING),
        ({"id": 11, "name": "build"}, CheckOutcome.PENDING),
        (workflow_run("queued", None), CheckOutcome.PENDING),
        (workflow_run("in_progress", None), CheckOutcome.PENDING),
        (workflow_run("waiting", None), CheckOutcome.PENDING),
        (workflow_run("requested", None), CheckOutcome.PENDING),
        (workflow_run("completed", 3), CheckOutcome.PENDING),
    ],
    ids=lambda value: (
        str(value) if isinstance(value, CheckOutcome) else f"{value.get('status')}-{value.get('conclusion')}"
    ),
)
def test_a_check_runs_status_and_conclusion_fold_into_one_outcome(run: dict[str, Any], outcome: CheckOutcome) -> None:
    harness = Harness({("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [run]})]})

    (check,) = harness.run(lambda forge: forge.checks("h1"))

    assert check.outcome is outcome


def test_a_check_carries_its_forge_word_and_log_link_for_display() -> None:
    run = workflow_run("completed", "failure", id=42, details_url="https://ci/42")
    harness = Harness({("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [run]})]})

    (check,) = harness.run(lambda forge: forge.checks("h1"))

    assert (check.id, check.name, check.detail, check.details_url) == ("42", "build", "failure", "https://ci/42")


def test_check_runs_are_paged_past_the_first_hundred() -> None:
    first = [workflow_run(id=n) for n in range(100)]
    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [
                reply(200, {"total_count": 101, "check_runs": first}),
                reply(200, {"total_count": 101, "check_runs": [workflow_run("completed", "failure", id=100)]}),
            ]
        }
    )

    checks = harness.run(lambda forge: forge.checks("h1"))

    assert len(checks) == 101 and checks[-1].outcome is CheckOutcome.FAILED
    assert [r.url.params["page"] for r in harness.recorded.requests] == ["1", "2", "1"]


def test_a_check_run_list_holding_something_other_than_runs_is_unavailable() -> None:
    harness = Harness(
        {("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": ["build"]})]}
    )

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.checks("h1"))


def test_a_comparison_carries_what_the_head_gate_and_base_merge_read() -> None:
    payload: dict[str, Any] = {
        "status": "ahead",
        "ahead_by": 2,
        "behind_by": 0,
        "total_commits": 2,
        "merge_base_commit": {"sha": "base"},
        "commits": [
            {"sha": "c1", "parents": [{"sha": "base"}]},
            {"sha": "c2", "parents": [{"sha": "c1"}, {"sha": "main"}]},
        ],
        "files": [
            {
                "filename": "b.py",
                "previous_filename": "a.py",
                "status": "renamed",
                "sha": "blob",
                "patch": "@@ -1 +1 @@\n-a\n+b",
                "additions": 1,
                "deletions": 1,
            }
        ],
    }
    harness = Harness({("GET", f"{REPO}/compare/base...c2"): [reply(200, payload)]})

    comparison = harness.run(lambda forge: forge.compare("base", "c2"))

    assert comparison.status is ComparisonStatus.AHEAD
    assert (comparison.ahead, comparison.behind, comparison.merge_base) == (2, 0, "base")
    assert [(c.revision, c.parents) for c in comparison.commits] == [("c1", ("base",)), ("c2", ("c1", "main"))]
    (file,) = comparison.files
    assert (file.path, file.previous_path, file.status, file.blob, file.additions, file.deletions) == (
        "b.py",
        "a.py",
        "renamed",
        "blob",
        1,
        1,
    )
    assert not comparison.commits_truncated and not comparison.files_truncated


def test_a_comparison_shorter_than_its_total_or_at_the_file_cap_says_so() -> None:
    files = [{"filename": f"f{n}", "status": "modified", "additions": 0, "deletions": 0} for n in range(300)]
    payload: dict[str, object] = {
        "status": "diverged",
        "ahead_by": 300,
        "behind_by": 1,
        "total_commits": 300,
        "commits": [{"sha": "c1", "parents": []}],
        "files": files,
    }
    harness = Harness({("GET", f"{REPO}/compare/a...b"): [reply(200, payload)]})

    comparison = harness.run(lambda forge: forge.compare("a", "b"))

    assert comparison.status is ComparisonStatus.DIVERGED
    assert comparison.commits_truncated and comparison.files_truncated


def test_immutable_comparison_reads_all_commit_pages_and_keeps_first_page_files() -> None:
    base, head = "a" * 40, "b" * 40
    commits = [{"sha": str(n), "parents": [{"sha": str(n - 1)}]} for n in range(251)]
    common: dict[str, Any] = {"status": "ahead", "ahead_by": 251, "behind_by": 0, "total_commits": 251}
    first = {**common, "commits": commits[:250], "files": [{"filename": "x", "status": "modified"}]}
    pages = [{**common, "commits": commits[start : start + 100]} for start in (0, 100, 200)]
    harness = Harness({("GET", f"{REPO}/compare/{base}...{head}"): [reply(200, p) for p in [first, *pages]]})

    comparison = harness.run(lambda forge: forge.compare(base, head, complete=True))

    assert not comparison.commits_truncated
    assert len(comparison.commits) == 251
    assert comparison.commits[-1].parents == ("249",)
    assert comparison.files[0].path == "x"
    assert [r.url.params.get("page") for r in harness.recorded.requests] == [None, "1", "2", "3"]


def test_ordinary_comparison_does_not_spend_additional_page_requests() -> None:
    base, head = "a" * 40, "b" * 40
    payload: dict[str, Any] = {
        "status": "ahead",
        "ahead_by": 251,
        "behind_by": 0,
        "total_commits": 251,
        "commits": [{"sha": str(n), "parents": []} for n in range(250)],
    }
    harness = Harness({("GET", f"{REPO}/compare/{base}...{head}"): [reply(200, payload)]})

    comparison = harness.run(lambda forge: forge.compare(base, head))

    assert comparison.commits_truncated
    assert len(harness.recorded.requests) == 1


def test_comparison_rejects_unreadable_parent_evidence_on_a_later_page() -> None:
    base, head = "a" * 40, "b" * 40
    commits: list[dict[str, Any]] = [{"sha": str(n), "parents": []} for n in range(250)]
    common: dict[str, Any] = {"status": "ahead", "ahead_by": 251, "behind_by": 0, "total_commits": 251}
    pages = [
        {**common, "commits": commits},
        {**common, "commits": commits[:100]},
        {**common, "commits": [{"sha": "missing-parents"}]},
    ]
    harness = Harness({("GET", f"{REPO}/compare/{base}...{head}"): [reply(200, p) for p in pages]})

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.compare(base, head, complete=True))


def test_a_branch_tip_is_its_refs_object_sha() -> None:
    harness = Harness({("GET", f"{REPO}/git/ref/heads/main"): [reply(200, {"object": {"sha": "tip"}})]})

    assert harness.run(lambda forge: forge.branch_tip("main")) == "tip"


def test_a_present_commit_carries_its_authored_instant() -> None:
    body = {"commit": {"author": {"date": "2026-10-01T09:30:00Z"}}}
    harness = Harness({("GET", f"{REPO}/commits/c1"): [reply(200, body)]})

    presence = harness.run(lambda forge: forge.commit_exists("c1"))

    assert presence == CommitPresence(True, datetime(2026, 10, 1, 9, 30, tzinfo=UTC))


def test_changes_filter_by_base_and_head_themselves_and_page_closed_ones() -> None:
    first = [pull(number=200 - n, state="closed", merged_at="2026-10-01T00:00:00Z") for n in range(99)]
    first.append(pull(number=1, state="closed") | {"base": {"ref": "release", "sha": "r"}})
    harness = Harness(
        {
            ("GET", f"{REPO}/pulls"): [
                reply(200, first),
                reply(200, [pull(number=50, state="closed") | {"head": {"ref": "other", "sha": "o"}}]),
            ]
        }
    )

    changes = harness.run(lambda forge: forge.changes(ChangeListing.CLOSED, "main", "feat"))

    assert [c.number for c in changes] == [200 - n for n in range(99)]
    params = harness.recorded.requests[0].url.params
    assert (params["state"], params["base"], params["head"], params["per_page"]) == (
        "closed",
        "main",
        "acme:feat",
        "100",
    )
    assert len(harness.recorded.requests) == 2


def test_open_change_posts_as_the_hub_user() -> None:
    harness = Harness({("POST", f"{REPO}/pulls"): [reply(201, pull(number=9))]})

    change = harness.run(lambda forge: forge.open_change("feat", "main", "Title", "Body"))

    assert change.number == 9
    sent = json.loads(harness.recorded.requests[0].content)
    assert sent == {"title": "Title", "head": "feat", "base": "main", "body": "Body", "user": "blizzard-hub"}


def test_every_call_carries_the_credential_and_the_default_attempt_timeout() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull())]})

    harness.run(lambda forge: forge.change(7))

    (request,) = harness.recorded.requests
    assert request.headers["authorization"] == "token tok"
    assert request.extensions["timeout"]["read"] == DEFAULT_ATTEMPT_TIMEOUT_SECONDS == 30.0


def test_every_call_carries_the_forges_configured_attempt_timeout() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull())]}, attempt_timeout_seconds=12.5)

    harness.run(lambda forge: forge.change(7))

    (request,) = harness.recorded.requests
    assert all(request.extensions["timeout"][phase] == 12.5 for phase in ("connect", "read", "write", "pool"))


def test_a_call_outliving_the_configured_timeout_fails_unavailable() -> None:
    harness = Harness(
        {("GET", f"{REPO}/pulls/7"): [httpx2.ReadTimeout("timed out")]},
        attempt_timeout_seconds=0.5,
        retry_delays_seconds=(),
    )

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.change(7))

    (request,) = harness.recorded.requests
    assert request.extensions["timeout"]["read"] == 0.5


def test_an_enterprise_server_origin_keeps_its_api_path() -> None:
    harness = Harness(
        {("GET", f"/api/v3{REPO}/pulls/7"): [reply(200, pull())]}, api_url="https://ghe.example.com/api/v3/"
    )

    harness.run(lambda forge: forge.change(7))

    assert str(harness.recorded.requests[0].url) == "https://ghe.example.com/api/v3/repos/acme/widget/pulls/7"


# Updates, merges, and re-runs


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (reply(202, {"message": "Updating pull request branch."}), UpdateOutcome.ACCEPTED),
        (reply(422, {"message": "merge conflict between base and head"}), UpdateOutcome.CONFLICT),
        (reply(422, {"message": "expected head sha didn't match current head ref"}), UpdateOutcome.REFUSED),
        (reply(405, {"message": "Pull Request is not mergeable"}), UpdateOutcome.REFUSED),
    ],
    ids=["accepted", "conflict", "other-422", "405"],
)
def test_update_from_base_answers_the_outcome_by_merge(answer: httpx2.Response, outcome: UpdateOutcome) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/update-branch"): [answer]})

    update = harness.run(lambda forge: forge.update_from_base(7, "h1"))

    assert (update.outcome, update.method) == (outcome, UpdateMethod.MERGE)
    assert json.loads(harness.recorded.requests[0].content) == {"expected_head_sha": "h1"}


@pytest.mark.parametrize("status", [401, 403])
def test_update_from_base_refused_the_credential_is_auth(status: int) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/update-branch"): [reply(status, {"message": "Forbidden"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.update_from_base(7, "h1"))

    assert raised.value.reason == ForgeRejected.AUTH


@pytest.mark.parametrize("method", list(MergeMethod))
def test_merge_answers_the_landed_revision_under_its_method(method: MergeMethod) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(200, {"merged": True, "sha": "landed"})]})

    assert harness.run(lambda forge: forge.merge(7, "h1", method, "msg")) == "landed"
    sent = json.loads(harness.recorded.requests[0].content)
    assert sent == {"commit_message": "msg", "sha": "h1", "merge_method": str(method), "user": "blizzard-hub"}


@pytest.mark.parametrize("status", [405, 409, 422])
def test_merge_refused_is_rejected_with_the_forges_message_and_never_retried(status: int) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(status, {"message": "Pull Request is not mergeable"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert raised.value.reason == "Pull Request is not mergeable"
    assert len(harness.recorded.requests) == 1


_RULESET_REFUSAL = "Repository rule violations found\n\n"


@pytest.mark.parametrize(
    ("message", "rule"),
    [
        (f"{_RULESET_REFUSAL}This branch must not contain merge commits.", BranchRule.LINEAR_HISTORY),
        (f"{_RULESET_REFUSAL}Commits must have verified signatures.", BranchRule.SIGNATURES),
        ("At least 1 approving review is required by reviewers with write access.", BranchRule.REVIEW),
        ("Review is required by reviewers with write access.", BranchRule.REVIEW),
        ("Waiting on code owner review from acme/owners.", BranchRule.REVIEW),
        ('Required status check "build" is expected.', BranchRule.REQUIRED_CHECK),
        ("2 of 2 required status checks are expected.", BranchRule.REQUIRED_CHECK),
    ],
    ids=["linear-history", "signatures", "approving-review", "review-required", "code-owner", "check", "checks"],
)
@pytest.mark.parametrize("status", [405, 409, 422])
def test_a_merge_refused_by_a_branch_rule_is_protected_naming_it(status: int, message: str, rule: BranchRule) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(status, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert (raised.value.reason, raised.value.rules) == (ForgeRejected.PROTECTED, (rule,))
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.status) == ("merge", status)
    assert len(harness.recorded.requests) == 1


def test_a_merge_refusal_naming_several_rules_names_each_once() -> None:
    message = (
        f"{_RULESET_REFUSAL}This branch must not contain merge commits.\nCommits must have verified signatures.\n"
        'Required status check "build" is expected.\nRequired status check "lint" is expected.'
    )
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert raised.value.reason == ForgeRejected.PROTECTED
    assert raised.value.rules == (BranchRule.LINEAR_HISTORY, BranchRule.SIGNATURES, BranchRule.REQUIRED_CHECK)


@pytest.mark.parametrize(
    "message",
    [f"{_RULESET_REFUSAL}Some rule GitHub adds later.", "Protected branch update failed for refs/heads/main."],
    ids=["ruleset", "classic"],
)
def test_a_protected_merge_refusal_naming_no_known_rule_names_none(message: str) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert (raised.value.reason, raised.value.rules) == (ForgeRejected.PROTECTED, ())
    assert raised.value.diagnostic is not None


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (409, "Head branch was modified. Review and try the merge again."),
        (405, "Base branch was modified. Review and try the merge again."),
    ],
    ids=["head", "base"],
)
def test_a_merge_refused_because_a_branch_moved_is_stale(status: int, message: str) -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(status, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert (raised.value.reason, raised.value.rules) == (ForgeRejected.STALE, ())


def test_a_secret_in_a_merge_refusal_is_redacted() -> None:
    message = f"{_RULESET_REFUSAL}Commits must have verified signatures. token ghp_leaked"
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.message.endswith("verified signatures. token [redacted]")
    assert "ghp_leaked" not in str(raised.value)


def test_a_refused_update_carries_the_forges_sanitized_answer() -> None:
    message = "merge conflict between base and head ghs_secret"
    harness = Harness({("PUT", f"{REPO}/pulls/7/update-branch"): [reply(422, {"message": message})]})

    update = harness.run(lambda forge: forge.update_from_base(7, "h1"))

    assert (update.outcome, update.detail) == (
        UpdateOutcome.CONFLICT,
        "HTTP 422: merge conflict between base and head [redacted]",
    )


# Branch rules

_RULES = f"{REPO}/rules/branches/main"
_BRANCH = f"{REPO}/branches/main"


def test_branch_rules_fold_the_rulesets_and_the_classic_required_checks() -> None:
    rulesets = [
        {"type": "required_linear_history", "ruleset_id": 1},
        {"type": "required_signatures", "ruleset_id": 1},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 1}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "build"}]}},
        {"type": "deletion"},
    ]
    branch = {
        "name": "main",
        "protected": True,
        "protection": {
            "enabled": True,
            "required_status_checks": {"contexts": ["lint", "build"], "checks": [{"context": "lint", "app_id": 1}]},
        },
    }
    harness = Harness({("GET", _RULES): [reply(200, rulesets)], ("GET", _BRANCH): [reply(200, branch)]})

    rules = harness.run(lambda forge: forge.branch_rules("main"))

    assert rules == BranchRules(linear_history=True, signatures=True, review=True, required_checks=("build", "lint"))


def test_branch_rules_of_an_unruled_branch_settle_only_the_required_checks() -> None:
    harness = Harness(
        {
            ("GET", _RULES): [reply(200, [])],
            ("GET", _BRANCH): [reply(200, {"name": "main", "protected": False})],
        }
    )

    rules = harness.run(lambda forge: forge.branch_rules("main"))

    assert rules == BranchRules(required_checks=())


def test_a_review_rule_requiring_no_approval_requires_no_review() -> None:
    rulesets = [{"type": "pull_request", "parameters": {"required_approving_review_count": 0}}]
    harness = Harness({("GET", _RULES): [reply(200, rulesets)], ("GET", _BRANCH): [reply(200, {"name": "main"})]})

    assert harness.run(lambda forge: forge.branch_rules("main")).review is None


def test_an_unreadable_rules_answer_is_unavailable() -> None:
    harness = Harness({("GET", _RULES): [reply(200, {"not": "a list"})], ("GET", _BRANCH): [reply(200, {})]})

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.branch_rules("main"))


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_rules_read_is_auth(status: int) -> None:
    harness = Harness({("GET", _RULES): [reply(status, {"message": "Resource not accessible by integration"})]})

    with pytest.raises(ForgeAuthRefused) as raised:
        harness.run(lambda forge: forge.branch_rules("main"))

    assert raised.value.diagnostic.endpoint == "GET /repos/{owner}/{repo}/rules/branches/{branch}"


@pytest.mark.parametrize("answer", [{"merged": True}, {"merged": False, "sha": "other"}])
def test_an_ambiguous_merge_answer_is_reconciled_by_the_caller(answer: dict[str, object]) -> None:
    harness = Harness(
        {
            ("PUT", f"{REPO}/pulls/7/merge"): [reply(200, answer)],
        }
    )

    with pytest.raises(ForgeRejected):
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))
    assert len(harness.recorded.requests) == 1


@pytest.mark.parametrize(
    ("status", "message", "expected"),
    [
        (201, "", Rerun(RerunOutcome.ACCEPTED)),
        (
            403,
            "The workflow run containing this job is already running",
            Rerun(RerunOutcome.RUN_IN_PROGRESS, "HTTP 403: The workflow run containing this job is already running"),
        ),
        (
            422,
            "This workflow is already running",
            Rerun(RerunOutcome.RUN_IN_PROGRESS, "HTTP 422: This workflow is already running"),
        ),
        (401, "nope", Rerun(RerunOutcome.REFUSED, "HTTP 401: nope")),
        (
            403,
            "Resource not accessible by personal access token",
            Rerun(RerunOutcome.REFUSED, "HTTP 403: Resource not accessible by personal access token"),
        ),
        (
            403,
            "Only jobs from the current attempt can be re-run",
            Rerun(RerunOutcome.REFUSED, "HTTP 403: Only jobs from the current attempt can be re-run"),
        ),
        (404, "Not Found", Rerun(RerunOutcome.REFUSED, "HTTP 404: Not Found")),
        (
            422,
            "Job is not a GitHub Actions job",
            Rerun(RerunOutcome.REFUSED, "HTTP 422: Job is not a GitHub Actions job"),
        ),
    ],
)
def test_rerun_check_reruns_the_actions_job_and_classifies_the_forges_answer(
    status: int, message: str, expected: Rerun
) -> None:
    harness = Harness({("POST", f"{REPO}/actions/jobs/11/rerun"): [reply(status, {"message": message})]})

    assert harness.run(lambda forge: forge.rerun_check("11")) == expected
    assert [(request.method, request.url.path) for request in harness.recorded.requests] == [
        ("POST", f"{REPO}/actions/jobs/11/rerun")
    ]


# Failures


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_credential_on_any_other_call_is_auth(status: int) -> None:
    harness = Harness({("GET", f"{REPO}/compare/a...b"): [reply(status, {"message": "Bad credentials"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.compare("a", "b"))

    assert raised.value.reason == ForgeRejected.AUTH


def test_a_refused_credential_carries_its_refusal_and_the_calls_diagnostic() -> None:
    answer = reply(
        401,
        {"message": "Bad credentials", "documentation_url": "https://docs.github.com/rest"},
        {"X-GitHub-Request-Id": "ABCD:1234"},
    )
    harness = Harness({("GET", f"{REPO}/commits/h/check-runs"): [answer]})

    with pytest.raises(ForgeAuthRefused) as raised:
        harness.run(lambda forge: forge.checks("h"))

    assert raised.value.reason == ForgeRejected.AUTH
    assert raised.value.refusal is AuthRefusal.CREDENTIAL_INVALID
    diagnostic = raised.value.diagnostic
    assert (diagnostic.status, diagnostic.operation, diagnostic.endpoint) == (
        401,
        "checks",
        "GET /repos/{owner}/{repo}/commits/{ref}/check-runs",
    )
    assert (diagnostic.repository, diagnostic.message, diagnostic.request_id) == (
        "acme/widget",
        "Bad credentials",
        "ABCD:1234",
    )
    assert diagnostic.documentation_url == "https://docs.github.com/rest"
    assert diagnostic.accepted_permissions is None


def test_a_refused_repository_probe_is_the_refusal_of_the_call_it_was_made_for() -> None:
    harness = Harness(
        {
            ("GET", f"{REPO}/pulls/7"): [reply(404, {"message": "Not Found"})],
            ("GET", REPO): [reply(403, {"message": "Resource not accessible by integration"})],
        }
    )

    with pytest.raises(ForgeAuthRefused) as raised:
        harness.run(lambda forge: forge.change(7))

    assert raised.value.refusal is AuthRefusal.PERMISSION_MISSING
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.endpoint) == (
        "change",
        "GET /repos/{owner}/{repo}",
    )


def test_a_rate_limited_403_is_rate_limited_never_an_auth_refusal() -> None:
    answer = reply(403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0"})
    harness = Harness({("GET", f"{REPO}/commits/h/check-runs"): [answer]})

    with pytest.raises(ForgeRateLimited):
        harness.run(lambda forge: forge.checks("h"))


def test_a_protected_ref_refusal_carries_a_sanitized_diagnostic() -> None:
    message = "Protected branch update failed for refs/heads/main. token ghp_leaked"
    harness = Harness(
        {
            ("GET", f"{REPO}/git/ref/heads/main"): [reply(200, {"object": {"sha": "a"}})],
            ("PATCH", f"{REPO}/git/refs/heads/main"): [reply(422, {"message": message})],
        }
    )

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.advance_ref("main", "a", "b"))

    assert raised.value.reason == ForgeRejected.PROTECTED
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.endpoint == "PATCH /repos/{owner}/{repo}/git/refs/heads/{branch}"
    assert raised.value.diagnostic.message == "Protected branch update failed for refs/heads/main. token [redacted]"
    assert "ghp_leaked" not in str(raised.value)


def test_a_disallowed_merge_method_carries_a_diagnostic() -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": "Squash merges are not allowed"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.SQUASH, "msg"))

    assert raised.value.reason == ForgeRejected.METHOD
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.status) == ("merge", 405)


def test_a_rebase_merge_of_an_unrebaseable_head_is_its_own_refusal() -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": "This branch can't be rebased"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.REBASE, "msg"))

    assert raised.value.reason == ForgeRejected.UNREBASEABLE
    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.status) == ("merge", 405)


def test_a_rejection_in_the_forges_own_words_carries_a_diagnostic() -> None:
    harness = Harness({("POST", f"{REPO}/pulls"): [reply(422, {"message": "A pull request already exists"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.open_change("feat", "main", "t", "b"))

    assert raised.value.diagnostic is not None
    assert (raised.value.diagnostic.operation, raised.value.diagnostic.endpoint) == (
        "open_change",
        "POST /repos/{owner}/{repo}/pulls",
    )
    assert raised.value.diagnostic.message == "A pull request already exists"


def test_an_unavailable_forges_message_carries_its_body_sanitized() -> None:
    body = "<html>  upstream \n failed Authorization: Bearer ghs_secret </html>"
    harness = Harness({("GET", f"{REPO}/pulls/7"): [httpx2.Response(502, content=body.encode())]})

    with pytest.raises(ForgeUnavailable) as raised:
        harness.run(lambda forge: forge.change(7))

    assert str(raised.value).endswith("HTTP 502: <html> upstream failed Authorization: [redacted] </html>")
    assert "ghs_secret" not in str(raised.value)


def test_any_other_4xx_is_rejected_with_the_forges_message() -> None:
    harness = Harness({("POST", f"{REPO}/pulls"): [reply(422, {"message": "A pull request already exists"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.open_change("feat", "main", "t", "b"))

    assert raised.value.reason == "A pull request already exists"


type _ForgeCall = Callable[[GitHubLanding], Awaitable[object]]

_NAMED_NOT_FOUND: list[tuple[tuple[str, str], _ForgeCall, ForgeObject]] = [
    (("GET", f"{REPO}/pulls/7"), lambda forge: forge.change(7), ForgeObject.CHANGE),
    (
        ("PUT", f"{REPO}/pulls/7/merge"),
        lambda forge: forge.merge(7, "h", MergeMethod.MERGE, "m"),
        ForgeObject.CHANGE,
    ),
    (("PUT", f"{REPO}/pulls/7/update-branch"), lambda forge: forge.update_from_base(7, "h"), ForgeObject.CHANGE),
    (("GET", f"{REPO}/compare/a...b"), lambda forge: forge.compare("a", "b"), ForgeObject.REVISION),
    (("GET", f"{REPO}/commits/h/check-runs"), lambda forge: forge.checks("h"), ForgeObject.REVISION),
]


@pytest.mark.parametrize(
    ("route", "call", "what"),
    _NAMED_NOT_FOUND,
    ids=["change", "merge", "update-branch", "compare", "checks"],
)
def test_a_404_with_the_repository_present_names_what_the_call_asked_for(
    route: tuple[str, str], call: Callable[[GitHubLanding], Awaitable[object]], what: ForgeObject
) -> None:
    harness = Harness({route: [reply(404, {"message": "Not Found"})], **_PRESENT})

    with pytest.raises(ForgeNotFound) as raised:
        harness.run(call)

    assert raised.value.what is what


_MISSING_REPOSITORY: list[tuple[tuple[str, str], _ForgeCall]] = [
    (("GET", f"{REPO}/pulls/7"), lambda forge: forge.change(7)),
    (("GET", f"{REPO}/git/ref/heads/main"), lambda forge: forge.branch_tip("main")),
    (("GET", f"{REPO}/commits/c1"), lambda forge: forge.commit_exists("c1")),
]


@pytest.mark.parametrize(
    ("route", "call"),
    _MISSING_REPOSITORY,
    ids=["change", "branch_tip", "commit_exists"],
)
def test_a_404_with_the_repository_missing_too_is_a_missing_repository(
    route: tuple[str, str], call: Callable[[GitHubLanding], Awaitable[object]]
) -> None:
    harness = Harness({route: [reply(404, {"message": "Not Found"})], **_ABSENT})

    with pytest.raises(ForgeNotFound) as raised:
        harness.run(call)

    assert raised.value.what is ForgeObject.REPOSITORY


def test_a_missing_branch_tip_on_a_present_repository_is_none() -> None:
    harness = Harness({("GET", f"{REPO}/git/ref/heads/gone"): [reply(404, {})], **_PRESENT})

    assert harness.run(lambda forge: forge.branch_tip("gone")) is None


def test_a_missing_commit_on_a_present_repository_is_absent() -> None:
    harness = Harness({("GET", f"{REPO}/commits/c1"): [reply(404, {})], **_PRESENT})

    assert harness.run(lambda forge: forge.commit_exists("c1")) == CommitPresence(False)


def test_the_probes_answer_is_kept_for_sixty_seconds() -> None:
    harness = Harness({("GET", f"{REPO}/git/ref/heads/gone"): [reply(404, {})], **_PRESENT})

    async def misses(forge: GitHubLanding) -> None:
        await forge.branch_tip("gone")
        harness.clock.advance(timedelta(seconds=59))
        await forge.branch_tip("gone")
        assert harness.recorded.paths().count(REPO) == 1
        harness.clock.advance(timedelta(seconds=1))
        await forge.branch_tip("gone")

    harness.run(misses)

    assert harness.recorded.paths().count(REPO) == 2


@pytest.mark.parametrize(
    ("status", "headers", "body", "resume_after"),
    [
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(_NOW.timestamp()) + 600)}, {}, 600),
        (429, {"retry-after": "30"}, {}, 30),
        (403, {"retry-after": "30", "x-ratelimit-reset": str(int(_NOW.timestamp()) + 600)}, {}, 30),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(_NOW.timestamp()) - 5)}, {}, 60),
        (429, {"retry-after": "0"}, {}, 60),
        (403, {}, {"message": "You have exceeded a secondary rate limit."}, 60),
        (403, {"retry-after": "10"}, {"message": "You have exceeded a secondary rate limit."}, 60),
        (403, {"retry-after": "120"}, {"message": "You have exceeded a secondary rate limit."}, 120),
    ],
    ids=[
        "reset",
        "retry-after",
        "retry-after-wins",
        "past-reset",
        "zero-retry-after",
        "secondary",
        "secondary-floor",
        "secondary-later",
    ],
)
def test_a_rate_limit_says_when_to_resume_and_is_never_retried(
    status: int, headers: dict[str, str], body: dict[str, str], resume_after: int
) -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(status, body, headers)]})

    with pytest.raises(ForgeRateLimited) as raised:
        harness.run(lambda forge: forge.change(7))

    assert raised.value.resume_at == _NOW + timedelta(seconds=resume_after)
    assert len(harness.recorded.requests) == 1 and harness.sleeps == []


def test_a_rate_limited_rerun_is_rate_limited_not_refused() -> None:
    harness = Harness({("POST", f"{REPO}/actions/jobs/11/rerun"): [reply(403, {}, {"x-ratelimit-remaining": "0"})]})

    with pytest.raises(ForgeRateLimited):
        harness.run(lambda forge: forge.rerun_check("11"))


@pytest.mark.parametrize(
    "failure",
    [reply(502, {}), reply(500), httpx2.ConnectError("refused"), httpx2.ReadTimeout("timed out")],
    ids=["502", "500", "refused", "timeout"],
)
def test_an_unavailable_forge_is_retried_after_one_then_three_seconds(failure: _Answer) -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [failure]})

    with pytest.raises(ForgeUnavailable) as raised:
        harness.run(lambda forge: forge.change(7))

    assert not isinstance(raised.value, ForgeRateLimited)
    assert harness.sleeps == [1.0, 3.0]
    assert len(harness.recorded.requests) == 3


def test_an_unavailable_forge_is_retried_after_exactly_its_configured_waits() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(502, {})]}, retry_delays_seconds=(2.0, 0.0, 5.5))

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.change(7))

    assert harness.sleeps == [2.0, 0.0, 5.5]
    assert len(harness.recorded.requests) == 4


def test_no_configured_waits_make_one_attempt_and_no_sleep() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(502, {})]}, retry_delays_seconds=())

    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.change(7))

    assert harness.sleeps == []
    assert len(harness.recorded.requests) == 1


def test_a_retry_that_gets_an_answer_answers_it() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(503), reply(200, pull())]})

    assert harness.run(lambda forge: forge.change(7)).number == 7
    assert harness.sleeps == [1.0]


def test_a_write_holds_the_credentials_lock_around_each_attempt_never_through_the_wait() -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(502), reply(200, {"merged": True, "sha": "x"})]})

    harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert harness.recorded.locked == [True, True]
    assert harness.lock_during_sleep == [False]


def test_a_read_takes_no_lock() -> None:
    harness = Harness({("GET", f"{REPO}/pulls/7"): [reply(200, pull())]})

    harness.run(lambda forge: forge.change(7))

    assert harness.recorded.locked == [False]


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("success", CheckOutcome.PASSED),
        ("failure", CheckOutcome.FAILED),
        ("error", CheckOutcome.FAILED),
        ("pending", CheckOutcome.PENDING),
    ],
)
def test_commit_status_is_evidence_alongside_check_runs(state: str, expected: CheckOutcome) -> None:
    from blizzard.hub.forge.landing import CheckSource

    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [workflow_run()]})],
            ("GET", f"{REPO}/commits/h1/status"): [
                reply(
                    200,
                    {
                        "state": state,
                        "total_count": 1,
                        "statuses": [{"id": 11, "context": "build", "state": state, "target_url": "https://ci/status"}],
                    },
                )
            ],
        }
    )
    run, status = harness.run(lambda forge: forge.checks("h1"))
    assert run.source is CheckSource.CHECK_RUN
    assert (status.source, status.outcome, status.details_url) == (CheckSource.STATUS, expected, "https://ci/status")
    assert status.id != run.id


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"state": "pending", "total_count": 1, "statuses": []},
        {"state": "pending", "total_count": 1, "statuses": [{"id": 1, "context": "ci", "state": "unknown"}]},
    ],
)
def test_unreadable_or_truncated_status_evidence_is_unavailable(payload: dict[str, Any]) -> None:
    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [workflow_run()]})],
            ("GET", f"{REPO}/commits/h1/status"): [reply(200, payload)],
        }
    )
    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.checks("h1"))


@pytest.mark.parametrize("count", [None, True, -1, 2])
def test_check_runs_require_a_complete_count(count: object) -> None:
    payload: dict[str, object] = {"check_runs": [workflow_run()]}
    if count is not None:
        payload["total_count"] = count
    harness = Harness({("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, payload)]})
    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.checks("h1"))


def test_full_last_page_fails_closed() -> None:
    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [
                reply(200, {"total_count": 101, "check_runs": [workflow_run(id=i) for i in range(100)]})
            ]
        }
    )
    with pytest.raises(ForgeUnavailable):
        harness.run(lambda forge: forge.checks("h1"))


def test_status_id_is_never_sent_to_rerun() -> None:
    harness = Harness({})
    assert harness.run(lambda forge: forge.rerun_check("status:123")).outcome is RerunOutcome.REFUSED
    assert harness.recorded.requests == []


def test_a_denied_status_read_does_not_leave_check_runs_green() -> None:
    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [workflow_run()]})],
            ("GET", f"{REPO}/commits/h1/status"): [reply(403, {"message": "Forbidden"})],
        }
    )
    with pytest.raises(ForgeRejected):
        harness.run(lambda forge: forge.checks("h1"))


def test_conditional_status_pages_are_each_revalidated() -> None:
    statuses = [{"id": i, "context": f"ci-{i}", "state": "success"} for i in range(101)]
    path = f"{REPO}/commits/h1/status"
    harness = Harness(
        {
            ("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 0, "check_runs": []})],
            ("GET", path): [
                reply(200, {"state": "success", "total_count": 101, "statuses": statuses[:100]}, {"ETag": '"p1"'}),
                reply(200, {"state": "success", "total_count": 101, "statuses": statuses[100:]}, {"ETag": '"p2"'}),
                reply(304),
                reply(304),
            ],
        }
    )

    async def twice(forge: GitHubLanding) -> None:
        assert len(await forge.checks("h1")) == 101
        assert len(await forge.checks("h1")) == 101

    harness.run(twice)
    requests = [r for r in harness.recorded.requests if r.url.path == path]
    assert [(r.url.params["page"], r.headers.get("if-none-match")) for r in requests] == [
        ("1", None),
        ("2", None),
        ("1", '"p1"'),
        ("2", '"p2"'),
    ]
