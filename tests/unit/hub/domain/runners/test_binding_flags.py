"""The flags a host's report raises against a runner's bindings and subscription, and the projects the matched peek
may offer from them (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.hub.domain.runners.bindings import (
    BindingFlags,
    WorkEligibility,
    claimable_projects,
    flag_bindings,
    offered_projects,
)
from winter_fleet.hub.domain.runners.host import Host, HostWorkspace
from winter_fleet.hub.domain.runners.registration import (
    DeclaredSubscription,
    RunnerBinding,
    RunnerRegistration,
    ServedEntry,
)

_AT = datetime(2026, 10, 12, tzinfo=UTC)
_A = RunnerBinding("alpha", "ws-a")
_X = RunnerBinding("beta", "ws-x")


def _host(*workspaces: str, roster: tuple[str, ...] = ("max",), reported: bool = True) -> Host:
    return Host(
        host_id="hs_1",
        name="box",
        added_at=_AT,
        registered_at=_AT if reported else None,
        workspaces=tuple(HostWorkspace(w) for w in workspaces),
        subscriptions=tuple(DeclaredSubscription(slug, slug, "anthropic") for slug in roster),
    )


def _runner(
    bindings: tuple[RunnerBinding, ...] | None, subscription: str | None = None, served: tuple[ServedEntry, ...] = ()
) -> RunnerRegistration:
    return RunnerRegistration(
        runner_id="rn_1",
        name="r",
        added_at=_AT,
        registered_at=_AT,
        hub_paused=False,
        host_id="hs_1",
        bindings=bindings,
        subscription=subscription,
        served=served,
    )


def test_nothing_is_flagged_without_a_host() -> None:
    assert flag_bindings((_X,), "nope", None) == BindingFlags()


def test_nothing_is_flagged_while_the_host_has_never_reported() -> None:
    assert flag_bindings((_X,), "nope", _host(reported=False)) == BindingFlags()


def test_a_binding_is_flagged_when_its_workspace_is_not_among_the_reported() -> None:
    flags = flag_bindings((_A, _X), None, _host("ws-a"))

    assert not flags.workspace_unreported(_A)
    assert flags.workspace_unreported(_X)
    assert not flags.subscription_unrostered


def test_a_subscription_is_flagged_when_it_is_set_and_outside_the_roster() -> None:
    assert flag_bindings((), "other", _host("ws-a")).subscription_unrostered
    assert not flag_bindings((), "max", _host("ws-a")).subscription_unrostered
    assert not flag_bindings((), None, _host("ws-a", roster=())).subscription_unrostered


def test_a_flagged_subscription_withholds_every_binding() -> None:
    flags = flag_bindings((_A,), "other", _host("ws-a"))

    assert not flags.workspace_unreported(_A)
    assert flags.withholds(_A)


_SERVED = (ServedEntry("alpha", "prj_a"), ServedEntry("beta", "prj_b"), ServedEntry("old", None))


def test_a_runner_without_bindings_is_offered_every_resolved_project_it_serves() -> None:
    assert offered_projects(_runner(None, served=_SERVED), _host()) == {"prj_a", "prj_b"}


def test_a_project_reached_only_through_flagged_bindings_is_not_offered() -> None:
    runner = _runner((_A, _X), "max", _SERVED)

    assert offered_projects(runner, _host("ws-a")) == {"prj_a"}
    assert offered_projects(runner, _host("ws-a", "ws-x")) == {"prj_a", "prj_b"}


def test_a_project_with_one_unflagged_binding_is_offered() -> None:
    runner = _runner((RunnerBinding("alpha", "ws-x"), _A), None, _SERVED[:1])

    assert offered_projects(runner, _host("ws-a")) == {"prj_a"}


def test_an_unrostered_subscription_offers_nothing() -> None:
    assert offered_projects(_runner((_A,), "other", _SERVED), _host("ws-a")) == frozenset()


def test_an_unrostered_subscription_without_bindings_offers_nothing() -> None:
    assert offered_projects(_runner(None, "other", _SERVED), _host()) == frozenset()


def test_projects_keeps_the_entry_a_single_name_matches_by_entry_or_by_resolved_id() -> None:
    runner = _runner((_A, _X), None, _SERVED)
    host = _host("ws-a", "ws-x")

    assert offered_projects(runner, host, projects=["beta"]) == {"prj_b"}
    assert offered_projects(runner, host, projects=["prj_b"]) == {"prj_b"}
    assert offered_projects(runner, host, projects=["gamma"]) == frozenset()
    assert offered_projects(runner, host, projects=["old"]) == frozenset()


def test_projects_keeps_the_union_of_the_entries_it_names() -> None:
    runner = _runner((_A, _X), None, _SERVED)
    host = _host("ws-a", "ws-x")

    assert offered_projects(runner, host, projects=["alpha", "prj_b"]) == {"prj_a", "prj_b"}
    assert offered_projects(runner, host, projects=["beta", "gamma"]) == {"prj_b"}
    assert offered_projects(runner, host, projects=[]) == frozenset()


def test_projects_cannot_widen_what_a_flag_withholds() -> None:
    runner = _runner((_A, _X), None, _SERVED)

    assert offered_projects(runner, _host("ws-a"), projects=["alpha", "beta"]) == {"prj_a"}


def test_projects_cannot_widen_what_a_flag_withholds_by_entry() -> None:
    runner = _runner((_X,), None, _SERVED)

    assert offered_projects(runner, _host("ws-a"), projects=["beta"]) == frozenset()


def test_a_runner_is_claimable_on_what_the_peek_offers_unless_a_runner_level_bar_stands() -> None:
    runner = _runner((_A, _X), "max", _SERVED)
    host = _host("ws-a")

    assert claimable_projects(runner, host) == offered_projects(runner, host) == {"prj_a"}
    for barred in (
        replace(runner, hub_paused=True),
        replace(runner, retired=True, retired_at=_AT, retired_by="op"),
        replace(runner, registered_at=None),
        replace(runner, version_refusal=VersionRefusalReason.TOO_OLD),
    ):
        assert claimable_projects(barred, host) == frozenset()


# --- The claim's reading of the same eligibility ---


def test_a_claim_is_admitted_only_through_an_unflagged_matching_binding_and_workspace() -> None:
    eligibility = WorkEligibility(_runner((_A, _X), served=_SERVED), _host("ws-a"))

    assert eligibility.admits_claim("prj_a", "ws-a")
    assert not eligibility.admits_claim("prj_a", "ws-x")  # another workspace
    assert not eligibility.admits_claim("prj_b", "ws-x")  # flagged: ws-x unreported
    assert not eligibility.admits_claim("prj_b", "ws-a")  # not that project's binding


def test_a_claim_judges_no_workspace_without_bindings_but_admits_nothing_with_an_empty_list() -> None:
    assert WorkEligibility(_runner(None, served=_SERVED), _host("ws-a")).admits_claim("prj_a", "anywhere")
    assert not WorkEligibility(_runner((), served=_SERVED), _host("ws-a")).admits_claim("prj_a", "ws-a")


def test_an_unrostered_subscription_admits_no_claim() -> None:
    eligibility = WorkEligibility(_runner(None, "other", served=_SERVED), _host("ws-a"))

    assert not eligibility.admits_claim("prj_a", "ws-a")
    assert eligibility.offered_projects() == frozenset()


def test_a_hostless_runner_with_bindings_still_needs_the_matching_workspace() -> None:
    eligibility = WorkEligibility(_runner((_A,), served=_SERVED), None)

    assert eligibility.admits_claim("prj_a", "ws-a")
    assert not eligibility.admits_claim("prj_a", "ws-b")


def test_with_duplicate_aliases_one_valid_matching_binding_is_enough() -> None:
    bindings = (RunnerBinding("alpha", "ws-x"), RunnerBinding("alpha", "ws-a"))
    eligibility = WorkEligibility(_runner(bindings, served=_SERVED), _host("ws-a"))

    assert eligibility.admits_claim("prj_a", "ws-a")
    assert not eligibility.admits_claim("prj_a", "ws-x")


def test_claim_limit_uses_the_bound_workspace_not_pool_capacity() -> None:
    host = replace(
        _host("ws-a", "ws-x"),
        workspaces=(HostWorkspace("ws-a", env_capacity=99, claim_limit=2), HostWorkspace("ws-x", claim_limit=0)),
    )
    eligibility = WorkEligibility(_runner((_A, _X), served=_SERVED), host)
    assert eligibility.admits_demand("prj_a", 2)
    assert not eligibility.admits_demand("prj_a", 3)
    assert not eligibility.admits_demand("prj_b", 1)


def test_claim_limit_defaults_to_one_without_binding_or_host_evidence() -> None:
    runner = _runner((_A,), served=_SERVED)
    for eligibility in (
        WorkEligibility(runner, None),
        WorkEligibility(runner, _host("ws-a", reported=False)),
        WorkEligibility(runner, _host("ws-x")),
        WorkEligibility(_runner(None, served=_SERVED), _host("ws-a")),
    ):
        assert eligibility.admits_demand("prj_a", 1)
        assert not eligibility.admits_demand("prj_a", 2)


def test_duplicate_resolved_bindings_use_the_first_workspace_for_peek() -> None:
    bindings = (RunnerBinding("alpha", "ws-a"), RunnerBinding("alias", "ws-x"))
    served = (ServedEntry("alpha", "prj_a"), ServedEntry("alias", "prj_a"))
    host = replace(_host("ws-a", "ws-x"), workspaces=(HostWorkspace("ws-a"), HostWorkspace("ws-x", claim_limit=3)))
    eligibility = WorkEligibility(_runner(bindings, served=served), host)
    assert not eligibility.admits_demand("prj_a", 2)
    assert eligibility.admits_demand("prj_a", 2, "ws-x")
