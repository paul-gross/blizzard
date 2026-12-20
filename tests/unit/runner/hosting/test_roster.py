"""The host roster's store-door rule, by value."""

from __future__ import annotations

from winter_fleet.runner.hosting.model import HostedRoster
from winter_fleet.runner.hosting.roster import HostRoster


def test_a_runner_is_hosted_through_a_door_when_retired_or_hosted_beside_the_file() -> None:
    roster = HostRoster(
        hosted=frozenset({"rn_file", "rn_retired", "rn_beside", "rn_both"}),
        split=HostedRoster(active=("rn_file", "rn_beside"), retired=frozenset({"rn_retired", "rn_both"})),
        beside_the_file=frozenset({"rn_beside", "rn_both", "rn_unhosted"}),
    )
    assert roster.through_a_door() == {"rn_retired", "rn_beside", "rn_both"}


def test_an_empty_roster_holds_no_runner_through_a_door() -> None:
    assert HostRoster().through_a_door() == frozenset()


def test_a_runner_is_named_by_its_stored_name_else_its_id() -> None:
    roster = HostRoster(names={"rn_a": "alpha"})
    assert (roster.name_of("rn_a"), roster.name_of("rn_b")) == ("alpha", "rn_b")


def test_named_beside_skips_siblings_and_store_doors_and_picks_oldest() -> None:
    roster = HostRoster(
        named=("rn_sibling", "rn_retired", "rn_beside", "rn_oldest", "rn_newer"),
        hosted=frozenset({"rn_retired", "rn_beside"}),
        split=HostedRoster(retired=frozenset({"rn_retired"})),
        beside_the_file=frozenset({"rn_beside"}),
    )
    assert roster.named_beside({"rn_sibling"}) == "rn_oldest"
    assert roster.named_beside({"rn_sibling", "rn_oldest", "rn_newer"}) is None


def test_named_beside_on_empty_roster() -> None:
    assert HostRoster().named_beside(set()) is None
