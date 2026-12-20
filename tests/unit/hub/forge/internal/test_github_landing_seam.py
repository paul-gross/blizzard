"""``GitHubLanding``'s ref operations, named refusals, and kept reads against a recorded ``httpx2`` transport (unit
tier)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.support.github_landing_harness import REPO, Harness, pull, reply, workflow_run
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.forges import FORGE_KIND_CAPABILITIES
from winter_fleet.hub.forge.internal.github_landing import GitHubLanding
from winter_fleet.hub.forge.internal.github_reads import ANSWERS_MAX, COMPARISONS_MAX, KeptAnswers, KeptComparisons
from winter_fleet.hub.forge.landing import Comparison, ComparisonStatus, ForgeRejected, MergeMethod

_TIP = {"object": {"sha": "a" * 40}}
_REF = f"{REPO}/git/ref/heads/main"
_REFS = f"{REPO}/git/refs/heads/main"


def test_branch_tip_distinguishes_the_mock_missing_ref_from_other_422s() -> None:
    missing = "ref does not resolve in acme/widget: main"
    harness = Harness({("GET", _REF): [reply(422, {"message": missing}), reply(422, {"message": "other"})]})
    assert harness.run(lambda forge: forge.branch_tip("main")) is None
    with pytest.raises(ForgeRejected):
        harness.run(lambda forge: forge.branch_tip("main"))


@pytest.mark.parametrize("message", ["ref does not resolve in acme/widget: other", "ref does not resolve in x/y: main"])
def test_branch_tip_does_not_hide_a_different_missing_ref(message: str) -> None:
    harness = Harness({("GET", _REF): [reply(422, {"message": message})]})
    with pytest.raises(ForgeRejected):
        harness.run(lambda forge: forge.branch_tip("main"))


def test_github_offers_the_four_new_capabilities() -> None:
    new = {Capability.REFS_ADVANCE, Capability.BRANCHES_MERGE, Capability.REFS_CREATE, Capability.REFS_DELETE}
    assert new <= GitHubLanding.OFFERED == FORGE_KIND_CAPABILITIES["github"]


# advance_ref


def test_advance_ref_patches_without_force_when_the_tip_is_the_expected_one() -> None:
    harness = Harness({("GET", _REF): [reply(200, _TIP)], ("PATCH", _REFS): [reply(200, {})]})

    harness.run(lambda forge: forge.advance_ref("main", "a" * 40, "b" * 40))

    sent = json.loads(harness.recorded.requests[-1].content)
    assert sent == {"sha": "b" * 40, "force": False}
    assert all(harness.recorded.locked[i] for i, r in enumerate(harness.recorded.requests) if r.method == "PATCH")


def test_advance_ref_with_a_moved_tip_is_stale_and_sends_no_patch() -> None:
    harness = Harness({("GET", _REF): [reply(200, _TIP)]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.advance_ref("main", "c" * 40, "b" * 40))

    assert raised.value.reason == ForgeRejected.STALE
    assert [r.method for r in harness.recorded.requests] == ["GET"]


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("Update is not a fast forward", "stale"),
        ("Update is not a fast forward - detail appended", "stale"),
        ("Protected branch update failed for refs/heads/main.", "protected"),
        ("Cannot update this protected ref.", "protected"),
        ("Repository rule violations found", "protected"),
        ('Required status check "ci" is expected.', "protected"),
    ],
)
def test_advance_ref_refusals_are_named_by_message_prefix(message: str, reason: str) -> None:
    harness = Harness({("GET", _REF): [reply(200, _TIP)], ("PATCH", _REFS): [reply(422, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.advance_ref("main", "a" * 40, "b" * 40))

    assert raised.value.reason == reason


# merge_into


def test_merge_into_answers_the_merge_commit_or_none_or_the_named_refusal() -> None:
    path = f"{REPO}/merges"
    harness = Harness(
        {
            ("POST", path): [
                reply(201, {"sha": "m" * 40}),
                reply(204),
                reply(409, {"message": "Merge conflict"}),
                reply(422, {"message": "Repository rule violations found for refs/heads/x-landing"}),
            ]
        }
    )

    assert harness.run(lambda forge: forge.merge_into("x", "r1", "msg")) == "m" * 40
    assert harness.run(lambda forge: forge.merge_into("x", "r1", "msg")) is None
    for reason in ("conflict", "protected"):
        with pytest.raises(ForgeRejected) as raised:
            harness.run(lambda forge: forge.merge_into("x", "r1", "msg"))
        assert raised.value.reason == reason
    sent: dict[str, Any] = json.loads(harness.recorded.requests[0].content)
    assert (sent["base"], sent["head"]) == ("x", "r1")


# create_ref / delete_ref


_CREATE = f"{REPO}/git/refs"
_EXISTS = {"message": "Reference already exists"}


def test_create_ref_at_the_same_revision_is_not_an_error() -> None:
    harness = Harness({("POST", _CREATE): [reply(422, _EXISTS)], ("GET", _REF): [reply(200, _TIP)]})

    harness.run(lambda forge: forge.create_ref("main", "a" * 40))


def test_create_ref_at_another_revision_is_stale() -> None:
    harness = Harness({("POST", _CREATE): [reply(422, _EXISTS)], ("GET", _REF): [reply(200, _TIP)]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.create_ref("main", "b" * 40))

    assert raised.value.reason == ForgeRejected.STALE


def test_create_ref_under_a_repository_rule_is_protected() -> None:
    harness = Harness({("POST", _CREATE): [reply(422, {"message": "Repository rule violations found"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.create_ref("main", "a" * 40))

    assert raised.value.reason == ForgeRejected.PROTECTED


@pytest.mark.parametrize("status", [404, 422])
def test_delete_ref_of_a_branch_already_gone_is_not_an_error(status: int) -> None:
    harness = Harness({("DELETE", _REFS): [reply(status, {"message": "Reference does not exist"})]})

    harness.run(lambda forge: forge.delete_ref("main"))


# merge's method refusal


def test_a_merge_method_refusal_is_method_and_keeps_the_forges_words() -> None:
    message = "Merge commits are not allowed on this repository"
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": message})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert raised.value.reason == ForgeRejected.METHOD
    assert message in str(raised.value)


def test_any_other_405_still_raises_the_forges_message() -> None:
    harness = Harness({("PUT", f"{REPO}/pulls/7/merge"): [reply(405, {"message": "Pull Request is not mergeable"})]})

    with pytest.raises(ForgeRejected) as raised:
        harness.run(lambda forge: forge.merge(7, "h1", MergeMethod.MERGE, "msg"))

    assert raised.value.reason == "Pull Request is not mergeable"


# recently_closed / change_checks


def test_recently_closed_is_one_page_ordered_by_update() -> None:
    harness = Harness({("GET", f"{REPO}/pulls"): [reply(200, [pull(number=3, state="closed")])]})

    found = harness.run(lambda forge: forge.recently_closed("main", 20))

    assert [c.number for c in found] == [3]
    params = harness.recorded.requests[0].url.params
    assert (params["state"], params["base"], params["sort"], params["direction"], params["per_page"]) == (
        "closed",
        "main",
        "updated",
        "desc",
        "20",
    )
    assert len(harness.recorded.requests) == 1


def test_change_checks_reads_the_checks_of_the_changes_head() -> None:
    harness = Harness(
        {
            ("GET", f"{REPO}/pulls/7"): [reply(200, pull())],
            ("GET", f"{REPO}/commits/h1/check-runs"): [reply(200, {"total_count": 1, "check_runs": [workflow_run()]})],
        }
    )

    found = harness.run(lambda forge: forge.change_checks(7))

    assert [c.name for c in found] == ["build"]
    assert harness.recorded.paths() == [f"{REPO}/pulls/7", f"{REPO}/commits/h1/check-runs", f"{REPO}/commits/h1/status"]


# kept reads


def test_a_304_is_answered_from_the_kept_body_and_sent_conditionally() -> None:
    path = f"{REPO}/pulls/7"
    harness = Harness({("GET", path): [reply(200, pull(), {"ETag": '"v1"'}), reply(304)]})

    first = harness.run(lambda forge: forge.change(7))
    both = harness.run(lambda forge: _twice(forge))

    assert both[0] == both[1] == first
    assert harness.recorded.requests[-1].headers["if-none-match"] == '"v1"'


async def _twice(forge: GitHubLanding) -> tuple[Any, Any]:
    return await forge.change(7), await forge.change(7)


def test_checks_always_reach_the_transport_even_after_an_all_completed_answer() -> None:
    path = f"{REPO}/commits/h1/check-runs"
    harness = Harness(
        {("GET", path): [reply(200, {"total_count": 1, "check_runs": [workflow_run()]}, {"ETag": '"c1"'})]}
    )

    async def thrice(forge: GitHubLanding) -> None:
        for _ in range(3):
            await forge.checks("h1")

    harness.run(thrice)

    assert len(harness.recorded.requests) == 6


def test_a_304_with_nothing_kept_is_asked_again_unconditionally() -> None:
    path = f"{REPO}/pulls/7"
    harness = Harness({("GET", path): [reply(200, pull())]})
    assert harness.run(lambda forge: forge.change(7)).number == 7
    assert "if-none-match" not in harness.recorded.requests[0].headers


_COMPARE: dict[str, object] = {
    "status": "ahead",
    "ahead_by": 1,
    "behind_by": 0,
    "total_commits": 1,
    "commits": [{"sha": "c1", "parents": []}],
    "files": [],
}


def test_a_compare_of_two_fixed_revisions_is_read_once() -> None:
    base, head = "a" * 40, "b" * 40
    harness = Harness({("GET", f"{REPO}/compare/{base}...{head}"): [reply(200, _COMPARE)]})

    async def twice(forge: GitHubLanding) -> None:
        await forge.compare(base, head)
        await forge.compare(base, head)

    harness.run(twice)

    assert len(harness.recorded.requests) == 1


def test_a_compare_naming_a_branch_is_sent_every_time_and_conditionally() -> None:
    head = "b" * 40
    harness = Harness({("GET", f"{REPO}/compare/main...{head}"): [reply(200, _COMPARE, {"ETag": '"k"'}), reply(304)]})

    async def twice(forge: GitHubLanding) -> None:
        await forge.compare("main", head)
        await forge.compare("main", head)

    harness.run(twice)

    assert len(harness.recorded.requests) == 2
    assert harness.recorded.requests[1].headers["if-none-match"] == '"k"'


_EMPTY_COMPARISON = Comparison(
    status=ComparisonStatus.IDENTICAL,
    ahead=0,
    behind=0,
    merge_base=None,
    commits=(),
    commits_truncated=False,
    files=(),
    files_truncated=False,
)


def test_the_stores_stay_within_their_bounds_and_evict_the_least_recently_used() -> None:
    answers = KeptAnswers(3)
    for key in "abc":
        answers.put(key, _kept(key))
    assert answers.get("a") is not None
    answers.put("d", _kept("d"))
    assert [answers.get(k) is not None for k in "abcd"] == [True, False, True, True]
    assert (ANSWERS_MAX, COMPARISONS_MAX) == (512, 64)
    comparisons = KeptComparisons()
    for n in range(COMPARISONS_MAX + 5):
        comparisons.put(str(n), _EMPTY_COMPARISON)
    assert len(comparisons) == COMPARISONS_MAX


def _kept(etag: str) -> Any:
    from winter_fleet.hub.forge.internal.github_reads import KeptAnswer

    return KeptAnswer(etag, 200, b"{}")
