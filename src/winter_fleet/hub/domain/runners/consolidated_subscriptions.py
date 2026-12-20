"""Consolidated subscriptions — the tenant's subscriptions grouped by the account fingerprint their samples report, so
one provider plan spent on several hosts reads as one entry.

Membership mirrors the cards the board shows: each live host's per-subscription usage views, then each live host-less
runner's. A hosted runner is never a member — its usage reads through its host. Grouping is display only; nothing
throttles on it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.runners.host import Host, HostUsage
from winter_fleet.hub.domain.runners.registration import (
    DeclaredSubscription,
    ExternalSubscriptionUsageWindow,
    PerSubscriptionUsageView,
    RunnerRegistration,
)


@domain_model
@dataclass(frozen=True)
class SubscriptionMember:
    """One owner's view of one subscription slug — a live host's (``host_id`` and ``host_name``) or a live host-less
    runner's (``runner_id``), with the live runners spending that slug and its declared provider, ``None`` when no
    declaration names one."""

    view: PerSubscriptionUsageView
    provider: str | None
    runners: tuple[str, ...]
    host_id: str | None = None
    host_name: str | None = None
    runner_id: str | None = None


@domain_model
@dataclass(frozen=True)
class ConsolidatedSubscription:
    """One plan: the members reporting ``fingerprint`` in member order, or a lone member with none. ``windows`` and
    ``sampled_at`` are the representative sample's — see :func:`_representative`."""

    fingerprint: str | None
    provider: str | None
    sampled_at: datetime | None
    windows: tuple[ExternalSubscriptionUsageWindow, ...]
    members: tuple[SubscriptionMember, ...]


def _spending_by_slug(under: Iterable[RunnerRegistration]) -> dict[str, list[str]]:
    """The ids of the live runners in ``under`` keyed by the subscription slug each is registered to spend, in order."""
    spending: dict[str, list[str]] = {}
    for runner in under:
        if not runner.retired and runner.subscription is not None:
            spending.setdefault(runner.subscription, []).append(runner.runner_id)
    return spending


def _provider(roster: Iterable[DeclaredSubscription] | None, slug: str) -> str | None:
    return next((d.provider for d in roster or () if d.slug == slug), None)


def host_members(
    host: Host, usage: HostUsage, under: Sequence[RunnerRegistration], *, now: datetime, stale_after: timedelta
) -> list[SubscriptionMember]:
    """A host's members, by slug — the views its card shows, each naming the live runners under it spending the slug."""
    spending = _spending_by_slug(under)
    return [
        SubscriptionMember(
            view=view,
            provider=_provider(host.subscriptions, view.slug),
            runners=tuple(spending.get(view.slug, ())),
            host_id=host.host_id,
            host_name=host.name,
        )
        for view in PerSubscriptionUsageView.over(
            usage.samples, usage.misses, host.subscriptions, now=now, stale_after=stale_after
        )
    ]


def runner_members(
    registration: RunnerRegistration, *, now: datetime, stale_after: timedelta
) -> list[SubscriptionMember]:
    """A host-less runner's members, by slug — the views its card shows, each spent by the runner when it is
    registered to that slug."""
    roster = registration.declared_subscriptions if registration.usage_roster is None else registration.usage_roster
    return [
        SubscriptionMember(
            view=view,
            provider=_provider(roster, view.slug),
            runners=(registration.runner_id,) if registration.subscription == view.slug else (),
            runner_id=registration.runner_id,
        )
        for view in PerSubscriptionUsageView.every(registration, now=now, stale_after=stale_after)
    ]


def tenant_members(
    hosts: Sequence[Host],
    usage: Mapping[str, HostUsage],
    under: Mapping[str, Sequence[RunnerRegistration]],
    runners: Iterable[RunnerRegistration],
    *,
    now: datetime,
    stale_after: timedelta,
) -> list[SubscriptionMember]:
    """The tenant's members in order: each of ``hosts``' as given, then each host-less runner's among ``runners``. A
    hosted runner is never a member of its own."""
    members: list[SubscriptionMember] = []
    for host in hosts:
        members.extend(
            host_members(host, usage[host.host_id], under.get(host.host_id, ()), now=now, stale_after=stale_after)
        )
    for runner in runners:
        if runner.host_id is None:
            members.extend(runner_members(runner, now=now, stale_after=stale_after))
    return members


def _representative(members: Sequence[SubscriptionMember]) -> PerSubscriptionUsageView | None:
    """The newest sample among the members not lapsed; the newest of any when every sampled member is; ``None`` with
    no sample at all. A tie keeps the earlier member."""
    sampled = [(m.view.sampled_at, m.view) for m in members if m.view.sampled_at is not None]
    pool = [pair for pair in sampled if pair[1].condition is None] or sampled
    if not pool:
        return None
    return max(pool, key=lambda pair: pair[0])[1]


def consolidate(members: Sequence[SubscriptionMember]) -> list[ConsolidatedSubscription]:
    """Group ``members`` into entries: members sharing a fingerprint form one entry, and a member with none is always
    its own. Members keep their given order inside an entry, and entries are ordered by their first member."""
    groups: list[list[SubscriptionMember]] = []
    by_fingerprint: dict[str, list[SubscriptionMember]] = {}
    for member in members:
        fingerprint = member.view.fingerprint
        if fingerprint is None:
            groups.append([member])
        elif fingerprint in by_fingerprint:
            by_fingerprint[fingerprint].append(member)
        else:
            by_fingerprint[fingerprint] = [member]
            groups.append(by_fingerprint[fingerprint])
    entries: list[ConsolidatedSubscription] = []
    for group in groups:
        representative = _representative(group)
        entries.append(
            ConsolidatedSubscription(
                fingerprint=group[0].view.fingerprint,
                provider=next((m.provider for m in group if m.provider is not None), None),
                sampled_at=representative.sampled_at if representative is not None else None,
                windows=representative.windows if representative is not None else (),
                members=tuple(group),
            )
        )
    return entries
