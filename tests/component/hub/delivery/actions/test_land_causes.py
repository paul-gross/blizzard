"""``land``'s causes against the in-memory forge double: what ends an attempt at merge and what waits, the one
``Cause:`` line and the forge's answer each unlanded repository's findings carry, the branch rules read only to explain,
and a poll timeout's findings saying only what was read (component tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from tests.support.github_double import RED, GitHubDouble, change, check, comparison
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
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.hub.delivery.actions.landing.findings import DeliveryCause
from winter_fleet.hub.domain.actions.visit import Visit
from winter_fleet.hub.domain.chunk.pr_markers import pr_marker_content
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.forge.landing import (
    BranchRule,
    BranchRules,
    CheckOutcome,
    CommitSummary,
    Comparison,
    ComparisonStatus,
    ForgeNotFound,
    ForgeObject,
    ForgeRejected,
    ForgeUnavailable,
    LandingOptions,
    Mergeability,
    MergeMethod,
    Update,
    UpdateMethod,
    UpdateOutcome,
)

_MERGE_THEN_REBASE = LandingOptions((MergeMethod.MERGE, MergeMethod.REBASE), UpdateMethod.MERGE)
_LINEAR = "Repository rule violations found\n\nThis branch must not contain merge commits."
_SIGNED = "Repository rule violations found\n\nCommits must have verified signatures."
_REVIEWED = "At least 1 approving review is required by reviewers with write access."
_CHECKED = 'Required status check "ci" is expected.'
_PENDING_CHECK = check("e2e", CheckOutcome.PENDING, "in_progress")


def _final(visit: Visit | None = None, *, waited: timedelta = timedelta(hours=3)) -> Visit:
    visit = visit or _visit()
    return replace(visit, final_pass=True, pending_since=visit.now - waited)


def _refused(message: str, *rules: BranchRule) -> ForgeRejected:
    return ForgeRejected(ForgeRejected.PROTECTED, message, rules=rules)


def _carrying(double: GitHubDouble, *parents: tuple[str, ...], truncated: bool = False) -> GitHubDouble:
    """``double``'s branch carrying commits with ``parents`` over the base."""
    commits = tuple(CommitSummary(f"c{index}", parent) for index, parent in enumerate(parents))
    double.repos[_WIDGET].compares[("main", _SUBMITTED)] = comparison(commits=commits, commits_truncated=truncated)
    return double


def _silent_compare(double: GitHubDouble, *, after: str = "merge") -> GitHubDouble:
    """``double`` whose comparisons of the branch against its base go unanswered once an ``after`` call was made, and
    are otherwise unknown."""

    def compare(*, base: str, head: str) -> Comparison:
        if (base, head) == ("main", _SUBMITTED) and double.named(after):
            raise ForgeUnavailable("server error")
        raise ForgeNotFound(ForgeObject.REVISION)

    double.repos[_WIDGET].replies["compare"] = [compare]
    return double


def _answered(refusal: Exception) -> str:
    """The ``Forge answer:`` line ``refusal`` renders as, its whitespace folded to one line."""
    return f"Forge answer: {' '.join(str(refusal).split())}"


def _landed_by_rebase(**_: object) -> str:
    return "landed-rebase"


def _findings(sink: _Sink) -> str:
    return sink.markers()["delivery-findings"]


# --- what ends an attempt at merge -----------------------------------------------------------------------------------


def test_a_linear_history_refusal_of_a_branch_carrying_a_merge_commit_bounces_as_a_conflict_on_its_first_pass() -> None:
    double = _carrying(_forge(replies={"merge": [_refused(_LINEAR, BranchRule.LINEAR_HISTORY)]}), ("a",), ("b", "c"))

    answer, sink = _land(double)

    assert answer.choice == "conflict" and answer.escalation is None
    assert [call["method"] for _, call in double.named("merge")] == [MergeMethod.MERGE]
    findings = _findings(sink)
    assert "Cause: `branch-rule/linear-history`" in findings
    assert "merge commits on the branch: c1" in findings
    assert "must not contain merge commits" in findings
    assert not sink.landings()


@pytest.mark.parametrize("truncated", [True, False], ids=["truncated", "unreadable"])
def test_a_linear_history_refusal_whose_branch_commits_cannot_be_read_in_full_bounces(truncated: bool) -> None:
    double = _forge(replies={"merge": [_refused(_LINEAR, BranchRule.LINEAR_HISTORY)]})
    if truncated:
        _carrying(double, ("a",), truncated=True)

    answer, sink = _land(double)

    assert answer.choice == "conflict"
    assert "Cause: `branch-rule/linear-history`" in _findings(sink)


def test_a_linear_history_refusal_whose_branch_commits_the_forge_did_not_answer_waits_as_a_silent_forge() -> None:
    double = _silent_compare(
        _forge(
            replies={
                "landing_options": [_MERGE_THEN_REBASE],
                "merge": [_refused(_LINEAR, BranchRule.LINEAR_HISTORY), _landed_by_rebase],
            }
        )
    )

    answer, sink = _land(double, _final())

    assert answer.choice == "pending" and answer.escalation is None
    assert [call["method"] for _, call in double.named("merge")] == [MergeMethod.MERGE]
    assert "Cause: `forge-silent`" in _findings(sink)
    assert not sink.landings()


def test_a_linear_history_refusal_of_a_branch_without_merge_commits_tries_the_next_allowed_method() -> None:
    double = _carrying(
        _forge(
            replies={
                "landing_options": [_MERGE_THEN_REBASE],
                "merge": [_refused(_LINEAR, BranchRule.LINEAR_HISTORY), _landed_by_rebase],
            }
        ),
        ("a",),
    )

    answer, sink = _land(double)

    assert answer.choice == "landed"
    assert [call["method"] for _, call in double.named("merge")] == [MergeMethod.MERGE, MergeMethod.REBASE]
    assert sink.landings()[0].revision == "landed-rebase"


@pytest.mark.parametrize(
    ("refusal", "cause"),
    [
        (_refused(_SIGNED, BranchRule.SIGNATURES), "branch-rule/signatures"),
        (_refused("Protected branch hook declined", BranchRule.OTHER), "branch-rule/other"),
        (_refused(f"{_SIGNED}\n{_REVIEWED}", BranchRule.SIGNATURES, BranchRule.REVIEW), "branch-rule/signatures"),
        (_refused("Protected branch update failed"), "branch-rule/other"),
    ],
    ids=["signatures", "other", "several-rules", "unrecognised"],
)
def test_a_rule_only_a_change_can_clear_fails_the_attempt_on_its_first_pass(refusal: ForgeRejected, cause: str) -> None:
    double = _forge(replies={"merge": [refusal]})

    answer, sink = _land(double)

    assert answer.choice == "failure" and answer.escalation is None
    assert [call["method"] for _, call in double.named("merge")] == [MergeMethod.MERGE]
    findings = _findings(sink)
    assert f"Cause: `{cause}`" in findings
    assert _answered(refusal) in findings
    assert f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1" in findings
    assert not sink.landings()


def test_an_unrecognised_protected_refusal_is_explained_by_the_branch_s_rules() -> None:
    double = _forge(
        replies={"merge": [_refused("Protected branch update failed")]},
        branch_rules={"main": BranchRules(signatures=True, required_checks=())},
    )

    answer, sink = _land(double)

    assert answer.choice == "failure"
    assert "Cause: `branch-rule/signatures`" in _findings(sink)
    assert [call["branch"] for _, call in double.named("branch_rules")] == ["main"]


@pytest.mark.parametrize(
    ("rules", "merges", "cause"),
    [
        (BranchRules(linear_history=True), (("a",), ("b", "c")), "branch-rule/linear-history"),
        (BranchRules(linear_history=True, signatures=True), (("a",),), "branch-rule/signatures"),
        (BranchRules(linear_history=True), (("a",),), "branch-rule/other"),
        (BranchRules(review=True), (("a",),), "branch-rule/other"),
        (BranchRules(required_checks=("ci",)), (("a",),), "branch-rule/other"),
    ],
    ids=["linear-with-merge-commit", "signatures", "linear-without-merge-commit", "review", "required-check"],
)
def test_an_unnamed_refusal_names_only_a_rule_that_could_have_refused_it(
    rules: BranchRules, merges: tuple[tuple[str, ...], ...], cause: str
) -> None:
    double = _carrying(
        _forge(replies={"merge": [_refused("Protected branch update failed")]}, branch_rules={"main": rules}), *merges
    )

    answer, sink = _land(double)

    assert answer.choice == "failure"
    assert f"Cause: `{cause}`" in _findings(sink)


@pytest.mark.parametrize(
    "failed",
    [ForgeUnavailable("server error"), ForgeRejected("Validation Failed"), ForgeRejected(ForgeRejected.AUTH)],
    ids=["silent", "refused", "credential"],
)
def test_a_failed_branch_rules_read_changes_no_outcome(failed: Exception) -> None:
    double = _forge(replies={"merge": [_refused("Protected branch update failed")], "branch_rules": [failed]})

    answer, sink = _land(double)

    assert answer.choice == "failure" and answer.escalation is None
    assert "Cause: `branch-rule/other`" in _findings(sink)


def test_a_failed_branch_rules_read_on_a_final_pass_changes_no_outcome() -> None:
    double = _forge(checks={_SUBMITTED: (_PENDING_CHECK,)}, replies={"branch_rules": [ForgeUnavailable("down")]})

    answer, sink = _land(double, _final())

    assert answer.choice == "pending" and answer.escalation is None
    assert "Cause: `checks-pending`" in _findings(sink)


@pytest.mark.parametrize(
    ("refusal", "cause"),
    [
        (_refused(_REVIEWED, BranchRule.REVIEW), "branch-rule/review"),
        (_refused(_CHECKED, BranchRule.REQUIRED_CHECK), "branch-rule/required-check"),
    ],
    ids=["review", "required-check"],
)
def test_a_refusal_naming_only_review_or_required_checks_waits_and_names_its_cause_at_the_timeout(
    refusal: ForgeRejected, cause: str
) -> None:
    double = _forge(replies={"merge": [refusal]})

    waiting, quiet = _land(double)
    timed_out, sink = _land(double, _final())

    assert waiting.choice == "pending" and "delivery-findings" not in quiet.markers()
    assert timed_out.choice == "pending"
    findings = _findings(sink)
    assert f"Cause: `{cause}`" in findings
    assert _answered(refusal) in findings
    assert f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1" in findings
    assert "  - build: success" in findings
    assert "No check failed." in findings and "No check state was read" not in findings


@pytest.mark.parametrize(
    "refusal",
    [
        ForgeRejected(ForgeRejected.STALE, "Head branch was modified. Review and try the merge again."),
        ForgeRejected("x"),
    ],
    ids=["stale", "unclassified"],
)
def test_a_stale_or_unclassified_refusal_waits_for_the_next_poll(refusal: ForgeRejected) -> None:
    double = _forge(replies={"merge": [refusal]})

    answer, sink = _land(double, _final())

    assert answer.choice == "pending"
    assert "Cause: `merge-undecided`" in _findings(sink)


def test_every_allowed_method_refused_fails_naming_each_refusal() -> None:
    double = _forge(
        replies={
            "landing_options": [_MERGE_THEN_REBASE],
            "merge": [ForgeRejected(ForgeRejected.METHOD, "Merge commits are not allowed on this repository.")],
        }
    )

    answer, sink = _land(double)

    assert answer.choice == "failure" and answer.escalation is None
    findings = _findings(sink)
    assert "Cause: `method-refused`" in findings
    assert "Merge commits are not allowed" in findings
    assert "Allowed merge methods: merge, rebase" in findings


def test_a_silent_forge_leaves_an_unnamed_refusal_s_outcome_unchanged() -> None:
    double = _silent_compare(
        _forge(
            replies={"merge": [_refused("Protected branch update failed")]},
            branch_rules={"main": BranchRules(linear_history=True)},
        )
    )

    answer, sink = _land(double)

    assert answer.choice == "failure" and answer.escalation is None
    assert "Cause: `branch-rule/other`" in _findings(sink)


def test_a_silent_forge_leaves_an_unrebaseable_head_s_bounce_unchanged() -> None:
    double = _silent_compare(
        _forge(
            rebaseable=False, replies={"landing_options": [LandingOptions((MergeMethod.REBASE,), UpdateMethod.REBASE)]}
        ),
        after="landing_options",
    )

    answer, sink = _land(double)

    assert answer.choice == "conflict" and answer.escalation is None
    findings = _findings(sink)
    assert "Cause: `unrebaseable`" in findings and "merge commits on the branch" not in findings


def test_an_unrebaseable_head_bounces_naming_its_merge_commits() -> None:
    double = _carrying(
        _forge(
            rebaseable=False, replies={"landing_options": [LandingOptions((MergeMethod.REBASE,), UpdateMethod.REBASE)]}
        ),
        ("a",),
        ("b", "c"),
    )

    answer, sink = _land(double)

    assert answer.choice == "conflict"
    findings = _findings(sink)
    assert "Cause: `unrebaseable`" in findings and "unrebaseable:" in findings
    assert "merge commits on the branch: c1" in findings


def test_a_refusal_ending_the_attempt_after_another_repository_landed_leaves_it_landed() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].replies["merge"] = [_refused(_SIGNED, BranchRule.SIGNATURES)]

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.choice == "failure"
    assert [landing.repo for landing in sink.landings()] == [_WIDGET]
    findings = _findings(sink)
    assert f"## {_GADGET}#1" in findings and "Cause: `branch-rule/signatures`" in findings
    assert findings.count("Cause:") == 1


# --- the cause and answer each repository's findings carry -----------------------------------------------------------


def _held_beside_a_conflict() -> tuple[GitHubDouble, Visit]:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].mergeability = Mergeability.CONFLICTING
    return double, _visit((_WIDGET, _GADGET))


def test_a_green_repository_beside_a_conflict_is_held() -> None:
    double, visit = _held_beside_a_conflict()

    answer, sink = _land(double, visit)

    assert answer.choice == "conflict"
    sections = {section.split("\n")[0]: section for section in _findings(sink).split("\n\n")}
    assert "Cause: `held`" in sections[f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1"]
    assert "Cause: `merge-conflict`" in sections[f"## {_GADGET}#1 — https://github.example/{_GADGET}/pull/1"]


@pytest.mark.parametrize(
    ("state", "cause", "answer"),
    [
        ({"mergeability": Mergeability.CONFLICTING}, "merge-conflict", None),
        (
            {
                "mergeability": Mergeability.BEHIND,
                "update": Update(UpdateOutcome.CONFLICT, UpdateMethod.MERGE, "HTTP 422: merge conflict"),
            },
            "merge-conflict",
            "HTTP 422: merge conflict",
        ),
        ({"checks": {_SUBMITTED: RED, "main": ()}}, "check-failed", None),
        ({"heads": {"feat/x": "f" * 40}}, "foreign-head", None),
    ],
    ids=["dirty", "update-conflict", "red-check", "foreign-head"],
)
def test_an_attempt_ending_at_once_names_its_cause_and_the_forge_s_answer(
    state: dict[str, object], cause: str, answer: str | None
) -> None:
    double = _forge(**state)

    _, sink = _land(double)

    marker = "delivery-findings/foreign-head" if cause == "foreign-head" else "delivery-findings"
    findings = sink.markers()[marker]
    assert f"Cause: `{cause}`" in findings
    if answer is not None:
        assert f"Forge answer: {answer}" in findings


def test_an_inherited_red_check_names_its_cause() -> None:
    double = _forge(checks={_SUBMITTED: RED, "main": RED})

    answer, sink = _land(double, offered=frozenset(Capability) - {Capability.CHECKS_RERUN})

    assert answer.choice == "inherited-failure"
    assert "Cause: `check-inherited`" in _findings(sink)


@pytest.mark.parametrize(
    ("state", "cause", "answer"),
    [
        (
            {
                "mergeability": Mergeability.BEHIND,
                "update": Update(UpdateOutcome.REFUSED, UpdateMethod.MERGE, "HTTP 422: protected"),
            },
            "behind-base",
            "HTTP 422: protected",
        ),
        ({"mergeability": Mergeability.DRAFT}, "merge-undecided", None),
        ({"checks": {_SUBMITTED: (_PENDING_CHECK,)}}, "checks-pending", None),
        ({"replies": {"change": [ForgeUnavailable("server error")]}}, "forge-silent", None),
    ],
    ids=["behind", "draft", "pending-checks", "silent-forge"],
)
def test_a_final_pass_s_wait_names_its_cause_and_the_forge_s_answer(
    state: dict[str, object], cause: str, answer: str | None
) -> None:
    double = _forge(**state)

    choice, sink = _land(double, _final())

    assert choice.choice == "pending"
    findings = _findings(sink)
    assert f"Cause: `{cause}`" in findings
    if answer is not None:
        assert f"Forge answer: {answer}" in findings


def test_a_credential_refused_at_merge_is_that_repository_s_alone() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_WIDGET].replies["merge"] = [ForgeRejected(ForgeRejected.AUTH)]

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)))

    assert answer.escalation is not None and answer.escalation.cause == EscalationCause.FORGE_AUTH
    sections = {section.split("\n")[0]: section for section in _findings(sink).split("\n\n")}
    assert "Cause: `credential`" in sections[f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1"]
    assert "Cause: `held`" in sections[f"## {_GADGET}#1 — https://github.example/{_GADGET}/pull/1"]


def test_a_rejected_credential_names_the_credential_cause_beside_its_escalation() -> None:
    double = _forge(replies={"checks": [ForgeRejected(ForgeRejected.AUTH)]})

    answer, sink = _land(double)

    assert answer.escalation is not None and answer.escalation.cause == EscalationCause.FORGE_AUTH
    findings = _findings(sink)
    assert "Cause: `credential`" in findings and "Needs a person:" in findings


def test_a_credential_refused_to_a_parked_repository_s_own_step_names_it_the_credential_cause() -> None:
    double = _forge(replies={"recently_closed": [ForgeRejected(ForgeRejected.AUTH)]})

    answer, sink = _land(double, _parked(_visit()))

    assert answer.escalation is not None and answer.escalation.cause == EscalationCause.FORGE_AUTH
    findings = _findings(sink)
    assert "Cause: `credential`" in findings and "Cause: `held`" not in findings


def test_a_fenced_landing_names_a_land_error_for_the_repository_it_never_stepped() -> None:
    double = _forge(_WIDGET, _GADGET)

    answer, sink = _land(double, _visit((_WIDGET, _GADGET)), _Sink(fence_landings=True))

    assert answer.choice == "failure"
    findings = _findings(sink)
    assert f"## {_GADGET}" in findings
    assert findings.count("Cause: `land-error`") == 2


def test_a_protected_fast_forward_advance_names_branch_rule_other_beside_its_escalation() -> None:
    double = _forge()
    state = double.repos[_WIDGET]
    state.compares[("base-tip", _SUBMITTED)] = comparison(ComparisonStatus.AHEAD)
    state.heads["main"] = "base-tip"
    state.replies["advance_ref"] = [ForgeRejected(ForgeRejected.PROTECTED, "protected branch")]
    visit = _visit()
    target = replace(visit.resolution.targets[0], landing_policy=LandingPolicy.FAST_FORWARD)
    visit = replace(visit, resolution=replace(visit.resolution, targets=(target,)))

    answer, sink = _land(double, visit)

    assert answer.escalation is not None and answer.escalation.cause == EscalationCause.BRANCH_PROTECTED
    assert "Cause: `branch-rule/other`" in _findings(sink)


def _fast(visit: Visit | None = None) -> Visit:
    visit = visit or _visit()
    targets = tuple(replace(target, landing_policy=LandingPolicy.FAST_FORWARD) for target in visit.resolution.targets)
    return replace(visit, resolution=replace(visit.resolution, targets=targets))


def _ahead(**state: object) -> GitHubDouble:
    double = _forge(**state)
    double.repos[_WIDGET].compares[("base-tip", _SUBMITTED)] = comparison(ComparisonStatus.AHEAD)
    double.repos[_WIDGET].heads["main"] = "base-tip"
    return double


def test_a_fast_forward_candidate_merge_conflict_names_its_cause_and_the_forge_s_answer() -> None:
    double = _ahead()
    double.repos[_WIDGET].compares[("base-tip", _SUBMITTED)] = comparison(ComparisonStatus.DIVERGED)
    refusal = ForgeRejected(ForgeRejected.CONFLICT, "Merge conflict")
    double.repos[_WIDGET].replies["merge_into"] = [refusal]

    answer, sink = _land(double, _fast())

    assert answer.choice == "conflict"
    findings = _findings(sink)
    assert "Cause: `merge-conflict`" in findings and _answered(refusal) in findings


@pytest.mark.parametrize(
    ("refusal", "cause"),
    [
        (ForgeRejected(ForgeRejected.STALE, "Reference cannot be updated"), "behind-base"),
        (ForgeRejected("Validation Failed"), "merge-undecided"),
    ],
    ids=["stale", "unclassified"],
)
def test_a_fast_forward_base_advance_refusal_keeps_the_checks_it_was_judged_on(
    refusal: ForgeRejected, cause: str
) -> None:
    double = _ahead(replies={"advance_ref": [refusal]})

    answer, sink = _land(double, _fast(_final()))

    assert answer.choice == "pending" and not sink.landings()
    findings = _findings(sink)
    assert f"## {_WIDGET}#- — feat/x\nCause: `{cause}`" in findings
    assert _answered(refusal) in findings
    assert "  - build: success" in findings and "No check failed." in findings


@pytest.mark.parametrize(
    ("state", "cause"),
    [
        ({"checks": {_SUBMITTED: (_PENDING_CHECK,)}}, "checks-pending"),
        ({"checks": {_SUBMITTED: ()}}, "checks-pending"),
        ({"replies": {"compare": [ForgeRejected("Validation Failed")]}}, "merge-undecided"),
    ],
    ids=["running", "none-reported", "unreadable-comparison"],
)
def test_a_fast_forward_final_pass_s_wait_names_its_cause(state: dict[str, object], cause: str) -> None:
    double = _ahead(**state)

    answer, sink = _land(double, _fast(_final()))

    assert answer.choice == "pending"
    assert f"Cause: `{cause}`" in _findings(sink)


def _parked(visit: Visit, *, index: int = 0, age: int = 0) -> Visit:
    """``visit`` with its repository at ``index`` parked, its change ``#1`` marked ``age`` hours ago."""
    repo = visit.resolution.qualified[index]
    content = pr_marker_content(repo, 1, f"https://github.example/{repo}/pull/1")
    marker = replace(
        _row(ArtifactKind.ASSET, f"delivery-pr/{repo}/1", content), produced_at=visit.now - timedelta(hours=age)
    )
    targets = tuple(
        replace(target, landing_policy=LandingPolicy.PARK) if at == index else target
        for at, target in enumerate(visit.resolution.targets)
    )
    return replace(visit, resolution=replace(visit.resolution, targets=targets), markers=(marker,))


def test_a_final_pass_that_cannot_read_a_change_still_links_the_one_an_earlier_pass_opened() -> None:
    url = f"https://github.example/{_WIDGET}/pull/1"
    marker = _row(ArtifactKind.ASSET, f"delivery-pr/{_WIDGET}/1", pr_marker_content(_WIDGET, 1, url))
    double = _forge(replies={"change": [ForgeUnavailable("server error")]})

    _, sink = _land(double, _final(replace(_visit(), markers=(marker,))))

    assert f"## {_WIDGET}#1 — {url}\nCause: `forge-silent`" in _findings(sink)


def test_a_parked_change_past_its_timeout_names_the_change_beside_its_escalation() -> None:
    double = _forge()
    double.repos[_WIDGET].changes[1] = change(_WIDGET, 1, branch="feat/x", sha=_SUBMITTED, base="main")

    answer, sink = _land(double, _parked(_visit(), age=168))

    assert answer.escalation is not None and answer.escalation.cause == EscalationCause.PARK_TIMEOUT
    findings = _findings(sink)
    assert f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1\nCause: `held`" in findings
    assert "park-timeout" in findings


def test_a_parked_change_awaiting_a_person_beside_a_conflict_is_held_naming_the_change() -> None:
    double = _forge(_WIDGET, _GADGET)
    double.repos[_GADGET].replies["recently_closed"] = [ForgeRejected("cannot read")]
    double.repos[_WIDGET].mergeability = Mergeability.CONFLICTING

    answer, sink = _land(double, _parked(_visit((_WIDGET, _GADGET)), index=1))

    assert answer.choice == "conflict"
    findings = _findings(sink)
    assert f"## {_GADGET}#1 — https://github.example/{_GADGET}/pull/1\nCause: `held`" in findings
    assert f"## {_WIDGET}#1 — https://github.example/{_WIDGET}/pull/1\nCause: `merge-conflict`" in findings
    assert "change #1 awaits a person's merge" in findings


def test_a_park_whose_change_the_forge_refused_to_open_names_its_cause_and_answer() -> None:
    refusal = ForgeRejected("Validation Failed: a pull request already exists")
    double = _forge(replies={"open_change": [refusal]})
    visit = _parked(_final())

    answer, sink = _land(double, replace(visit, markers=()))

    assert answer.choice == "pending"
    findings = _findings(sink)
    assert "Cause: `merge-undecided`" in findings and _answered(refusal) in findings


# --- the branch rules read only to explain ---------------------------------------------------------------------------


def test_a_refused_credential_on_a_final_pass_s_explanatory_checks_read_changes_no_outcome() -> None:
    double = _forge(mergeability=Mergeability.DRAFT, replies={"checks": [ForgeRejected(ForgeRejected.AUTH)]})

    answer, sink = _land(double, _final())

    assert answer.choice == "pending" and answer.escalation is None
    assert len(double.named("checks")) == 1
    assert "Cause: `merge-undecided`" in _findings(sink)


def test_an_ordinary_waiting_poll_makes_no_branch_rules_read() -> None:
    double = _forge(checks={_SUBMITTED: (_PENDING_CHECK,)}, branch_rules={"main": BranchRules(required_checks=("ci",))})

    for _ in range(3):
        assert _land(double)[0].choice == "pending"

    assert double.named("branch_rules") == []


def test_a_final_pass_lists_required_checks_not_reported_beside_those_still_running() -> None:
    double = _forge(checks={_SUBMITTED: (_PENDING_CHECK,)}, branch_rules={"main": BranchRules(required_checks=("ci",))})

    _, sink = _land(double, _final())

    findings = _findings(sink)
    assert "Cause: `checks-pending`" in findings
    assert "  - ci: required, not reported" in findings


def test_a_final_pass_with_nothing_reported_pending_names_the_required_check_rule() -> None:
    double = _forge(checks={_SUBMITTED: ()}, branch_rules={"main": BranchRules(required_checks=("ci",))})

    answer, sink = _land(double, _final())

    assert answer.choice == "pending"
    findings = _findings(sink)
    assert "Cause: `branch-rule/required-check`" in findings
    assert "  - ci: required, not reported" in findings


# --- a poll timeout says only what was read --------------------------------------------------------------------------


def test_a_timeout_states_the_wait_that_no_check_failed_and_each_unfinished_check() -> None:
    double = _forge(checks={_SUBMITTED: (check("lint"), _PENDING_CHECK)})

    answer, sink = _land(double, _final(waited=timedelta(hours=3, minutes=5)))

    assert answer.choice == "pending"
    findings = _findings(sink)
    assert findings.startswith("The poll timed out after waiting 3h 5m.\nNo check failed.\n")
    assert f"Unfinished: {_WIDGET}: e2e" in findings
    assert "e2e: in_progress — unfinished when the visit ended" in findings


def test_a_timeout_waiting_on_an_inherited_red_check_names_it_and_never_claims_none_failed() -> None:
    double = _forge(checks={_SUBMITTED: (*RED, _PENDING_CHECK), "main": RED})

    _, sink = _land(double, _final())

    findings = _findings(sink)
    assert "Cause: `check-inherited`" in findings
    assert f"Red checks: {_WIDGET}: build." in findings
    assert "No check failed." not in findings


def test_a_timeout_whose_checks_were_never_read_says_so_and_never_claims_none_failed() -> None:
    double = _forge(mergeability=Mergeability.BEHIND, checks={_SUBMITTED: None})

    _, sink = _land(double, _final())

    findings = _findings(sink)
    assert "Cause: `behind-base`" in findings
    assert f"No check state was read for: {_WIDGET}." in findings
    assert "No check failed." not in findings


def test_only_the_final_pass_s_findings_open_with_the_wait() -> None:
    double = _forge(mergeability=Mergeability.CONFLICTING)

    _, sink = _land(double, _final())

    assert not _findings(sink).startswith("The poll timed out")


def test_the_causes_are_the_closed_vocabulary_a_reader_parses() -> None:
    assert [cause.value for cause in DeliveryCause] == [
        "merge-conflict",
        "unrebaseable",
        "method-refused",
        "non-linear",
        "multi-commit",
        "branch-rule/linear-history",
        "branch-rule/signatures",
        "branch-rule/review",
        "branch-rule/required-check",
        "branch-rule/other",
        "behind-base",
        "check-failed",
        "check-inherited",
        "checks-pending",
        "forge-silent",
        "credential",
        "land-error",
        "foreign-head",
        "merge-undecided",
        "visit-refused",
        "held",
    ]
