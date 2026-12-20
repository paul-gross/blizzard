"""The tenant's subscriptions grouped by account fingerprint: which members share an entry, which sample an entry
shows, and the order of members and entries (unit tier)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from winter_fleet.hub.domain.runners.consolidated_subscriptions import (
    ConsolidatedSubscription,
    SubscriptionMember,
    consolidate,
    host_members,
    runner_members,
    tenant_members,
)
from winter_fleet.hub.domain.runners.host import Host, HostUsage
from winter_fleet.hub.domain.runners.registration import (
    CREDENTIAL_LAPSED_CONDITION,
    DeclaredSubscription,
    ExternalSubscriptionUsageWindow,
    PerSubscriptionUsageView,
    RunnerRegistration,
    SubscriptionUsageMiss,
    SubscriptionUsageSample,
)

_AT = datetime(2026, 10, 12, 8, tzinfo=UTC)
_SHARED = "a" * 64
_OTHER = "b" * 64


def _windows(pct: float) -> tuple[ExternalSubscriptionUsageWindow, ...]:
    return (ExternalSubscriptionUsageWindow("5h", pct, _AT + timedelta(hours=5), 18000),)


def _member(
    owner: str,
    slug: str,
    *,
    fingerprint: str | None,
    sampled: int | None = 0,
    lapsed: bool = False,
    provider: str | None = "anthropic",
) -> SubscriptionMember:
    view = PerSubscriptionUsageView(
        slug=slug,
        name=slug.title(),
        sampled_at=_AT + timedelta(minutes=sampled) if sampled is not None else None,
        windows=_windows(float(sampled or 0)) if sampled is not None else (),
        condition=CREDENTIAL_LAPSED_CONDITION if lapsed else None,
        miss_reason="credential_lapsed" if lapsed else None,
        missed_at=_AT + timedelta(hours=1) if lapsed else None,
        fingerprint=fingerprint,
    )
    return SubscriptionMember(view=view, provider=provider, runners=(), host_id=owner, host_name=owner)


def _owners(entry: ConsolidatedSubscription) -> list[tuple[str | None, str]]:
    return [(m.host_id, m.view.slug) for m in entry.members]


def test_members_sharing_a_fingerprint_form_one_entry_under_any_slug() -> None:
    entries = consolidate(
        [
            _member("a", "max", fingerprint=_SHARED),
            _member("a", "pro", fingerprint=_OTHER),
            _member("b", "claude", fingerprint=_SHARED),
        ]
    )

    assert [(e.fingerprint, _owners(e)) for e in entries] == [
        (_SHARED, [("a", "max"), ("b", "claude")]),
        (_OTHER, [("a", "pro")]),
    ]


def test_a_member_with_no_fingerprint_is_always_its_own_entry() -> None:
    entries = consolidate(
        [
            _member("a", "max", fingerprint=None),
            _member("b", "max", fingerprint=None),
            _member("c", "max", fingerprint=None, sampled=None),
        ]
    )

    assert [(e.fingerprint, _owners(e)) for e in entries] == [
        (None, [("a", "max")]),
        (None, [("b", "max")]),
        (None, [("c", "max")]),
    ]


def test_the_entry_shows_the_newest_fresh_sample_and_each_member_keeps_its_own_condition() -> None:
    (entry,) = consolidate(
        [
            _member("a", "max", fingerprint=_SHARED, sampled=10),
            _member("b", "max", fingerprint=_SHARED, sampled=20),
            _member("c", "max", fingerprint=_SHARED, sampled=30, lapsed=True),
        ]
    )

    assert (entry.sampled_at, entry.windows) == (_AT + timedelta(minutes=20), _windows(20.0))
    assert [m.view.condition for m in entry.members] == [None, None, CREDENTIAL_LAPSED_CONDITION]


def test_an_all_lapsed_entry_shows_the_newest_sample() -> None:
    (entry,) = consolidate(
        [
            _member("a", "max", fingerprint=_SHARED, sampled=30, lapsed=True),
            _member("b", "max", fingerprint=_SHARED, sampled=10, lapsed=True),
        ]
    )

    assert (entry.sampled_at, entry.windows) == (_AT + timedelta(minutes=30), _windows(30.0))


def test_an_entry_with_no_sample_has_no_instant_and_no_windows() -> None:
    (entry,) = consolidate([_member("a", "max", fingerprint=None, sampled=None)])

    assert (entry.sampled_at, entry.windows) == (None, ())


def test_the_provider_is_the_first_declared_one_in_member_order() -> None:
    (entry,) = consolidate(
        [
            _member("a", "max", fingerprint=_SHARED, provider=None),
            _member("b", "max", fingerprint=_SHARED, provider="openai"),
            _member("c", "max", fingerprint=_SHARED, provider="anthropic"),
        ]
    )
    (rosterless,) = consolidate([_member("a", "max", fingerprint=None, provider=None)])

    assert (entry.provider, rosterless.provider) == ("openai", None)


def test_entries_are_ordered_by_their_first_member() -> None:
    entries = consolidate(
        [
            _member("a", "max", fingerprint=_OTHER),
            _member("a", "pro", fingerprint=None),
            _member("b", "claude", fingerprint=_SHARED),
            _member("b", "max", fingerprint=_OTHER),
        ]
    )

    assert [_owners(e) for e in entries] == [
        [("a", "max"), ("b", "max")],
        [("a", "pro")],
        [("b", "claude")],
    ]


def _runner(
    runner_id: str,
    *,
    subscription: str | None,
    retired: bool = False,
    host_id: str | None = None,
    declared_subscriptions: tuple[DeclaredSubscription, ...] | None = None,
) -> RunnerRegistration:
    return RunnerRegistration(
        runner_id=runner_id,
        name=runner_id,
        added_at=_AT,
        registered_at=_AT,
        hub_paused=False,
        subscription=subscription,
        retired=retired,
        host_id=host_id,
        declared_subscriptions=declared_subscriptions,
    )


def test_a_hosts_members_follow_its_roster_by_slug_naming_its_live_spenders() -> None:
    host = Host(
        host_id="hs_1",
        name="box",
        added_at=_AT,
        subscriptions=(
            DeclaredSubscription("pro", "Pro", "openai"),
            DeclaredSubscription("max", "Max", "anthropic"),
        ),
    )
    usage = HostUsage(
        samples=(SubscriptionUsageSample("max", "Max", _AT, _windows(1.0), fingerprint=_SHARED),),
        misses=(SubscriptionUsageMiss("pro", "Pro", _AT, "credential_lapsed"),),
    )
    under = [
        _runner("rn_1", subscription="max", host_id="hs_1"),
        _runner("rn_2", subscription="max", host_id="hs_1", retired=True),
        _runner("rn_3", subscription=None, host_id="hs_1"),
    ]

    members = host_members(host, usage, under, now=_AT, stale_after=timedelta(minutes=15))

    assert [(m.view.slug, m.provider, m.runners, m.host_id, m.host_name, m.runner_id) for m in members] == [
        ("max", "anthropic", ("rn_1",), "hs_1", "box", None),
        ("pro", "openai", (), "hs_1", "box", None),
    ]
    assert [m.view.fingerprint for m in members] == [_SHARED, None]


def test_a_host_less_runners_members_name_it_as_the_spender_of_its_registered_slug() -> None:
    runner = _runner(
        "rn_solo",
        subscription="max",
        declared_subscriptions=(
            DeclaredSubscription("max", "Max", "anthropic"),
            DeclaredSubscription("plus", "Plus", "openai"),
        ),
    )

    members = runner_members(runner, now=_AT, stale_after=timedelta(minutes=15))

    assert [(m.view.slug, m.provider, m.runners, m.runner_id, m.host_id) for m in members] == [
        ("max", "anthropic", ("rn_solo",), "rn_solo", None),
        ("plus", "openai", (), "rn_solo", None),
    ]


def test_tenant_members_are_the_hosts_in_order_then_only_host_less_runners() -> None:
    roster = (DeclaredSubscription("max", "Max", "anthropic"),)
    hosts = [Host(host_id=h, name=h, added_at=_AT, subscriptions=roster) for h in ("hs_late", "hs_early")]
    solo = _runner("rn_solo", subscription="max", declared_subscriptions=roster)
    hosted = _runner("rn_hosted", subscription="max", host_id="hs_late", declared_subscriptions=roster)
    usage = {h.host_id: HostUsage(samples=(), misses=()) for h in hosts}

    members = tenant_members(hosts, usage, {}, [hosted, solo], now=_AT, stale_after=timedelta(minutes=15))

    assert [(m.host_id, m.runner_id) for m in members] == [("hs_late", None), ("hs_early", None), (None, "rn_solo")]
