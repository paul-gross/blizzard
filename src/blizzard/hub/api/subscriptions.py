"""Subscription routes — the tenant's subscriptions consolidated across hosts by the account fingerprint each sample
reports. The grouping rule is :mod:`blizzard.hub.domain.runners.consolidated_subscriptions`; this controller reads,
builds the members, and maps the entries to the wire."""

from __future__ import annotations

from datetime import datetime

from dishka.integrations.fastapi import inject_sync
from fastapi import APIRouter, Depends

from blizzard.auth_core import Permission
from blizzard.foundation.instants import iso_utc
from blizzard.foundation.subscription_miss import SampleMissReason
from blizzard.hub.api.auth import reject_runner_principal
from blizzard.hub.api.auth_session import require, tenant_bound
from blizzard.hub.api.runners import Clock, Hosts, Runners, window_views
from blizzard.hub.domain.runners.consolidated_subscriptions import (
    ConsolidatedSubscription,
    SubscriptionMember,
    consolidate,
    host_members,
    runner_members,
)
from blizzard.wire.host import (
    ConsolidatedSubscriptionListResponse,
    ConsolidatedSubscriptionView,
    SubscriptionMemberView,
)

router = APIRouter(
    prefix="/api", tags=["subscriptions"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


def _iso_or_none(value: datetime | None) -> str | None:
    return iso_utc(value) if value is not None else None


def _member_view(member: SubscriptionMember) -> SubscriptionMemberView:
    view = member.view
    return SubscriptionMemberView(
        host_id=member.host_id,
        host_name=member.host_name,
        runner_id=member.runner_id,
        slug=view.slug,
        name=view.name,
        sampled_at=_iso_or_none(view.sampled_at),
        condition=view.condition,
        miss_reason=SampleMissReason.recognized(view.miss_reason),
        missed_at=_iso_or_none(view.missed_at),
        runners=list(member.runners),
    )


def _entry_view(entry: ConsolidatedSubscription) -> ConsolidatedSubscriptionView:
    return ConsolidatedSubscriptionView(
        fingerprint=entry.fingerprint,
        provider=entry.provider,
        sampled_at=_iso_or_none(entry.sampled_at),
        windows=window_views(entry.windows),
        members=[_member_view(m) for m in entry.members],
    )


@router.get(
    "/subscriptions",
    response_model=ConsolidatedSubscriptionListResponse,
    dependencies=[Depends(require(Permission.FLEET_VIEW))],
)
@inject_sync
def list_subscriptions(hosts: Hosts, registry: Runners, clock: Clock) -> ConsolidatedSubscriptionListResponse:
    """The tenant's subscriptions, consolidated by fingerprint: each live host's, oldest added first, then each live
    host-less runner's, by slug within an owner; retired hosts and runners are excluded. Not paged: a tenant has a
    handful of hosts and runners, and callers read the whole roster."""
    now = clock.now()
    listed = hosts.list_hosts(include_retired=False)
    host_ids = [h.host_id for h in listed]
    usage = hosts.usage_of(host_ids)
    under = registry.runners_under(host_ids)
    members: list[SubscriptionMember] = []
    for host in listed:
        members.extend(host_members(host, usage[host.host_id], under.get(host.host_id, []), now=now))
    for runner in registry.list_runners(include_retired=False):
        if runner.host_id is None:
            members.extend(runner_members(runner, now=now))
    return ConsolidatedSubscriptionListResponse(subscriptions=[_entry_view(e) for e in consolidate(members)])
