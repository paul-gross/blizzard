"""Subscription routes — the tenant's subscriptions consolidated across hosts by the account fingerprint each sample
reports. The grouping rule is :mod:`winter_fleet.hub.domain.runners.consolidated_subscriptions`; this controller reads,
and maps the entries to the wire. ``tenant_members`` there builds the members."""

from __future__ import annotations

from datetime import datetime

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.hub.api.access import gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.runners import window_views
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits
from winter_fleet.hub.domain.runners.consolidated_subscriptions import (
    ConsolidatedSubscription,
    SubscriptionMember,
    consolidate,
    tenant_members,
)
from winter_fleet.hub.domain.runners.host import IReadHostRegistry
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, LiveUsageStaleAfter
from winter_fleet.wire.host import (
    ConsolidatedSubscriptionListResponse,
    ConsolidatedSubscriptionView,
    SubscriptionMemberView,
)

router = APIRouter(
    prefix="/api", tags=["subscriptions"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)


class SubscriptionLoader:
    """Loads the tenant's consolidated subscriptions: the host roster, its usage, its runners, and the host-less
    runners read on one read unit, so membership and samples come from one committed state."""

    def __init__(
        self,
        units: IHubReadUnits,
        hosts: IReadHostRegistry,
        runners: IReadRunnerRegistry,
        clock: IClock,
        usage_stale: LiveUsageStaleAfter,
    ) -> None:
        self._units = units
        self._hosts = hosts
        self._runners = runners
        self._clock = clock
        self._usage_stale = usage_stale

    def load(self) -> list[ConsolidatedSubscription]:
        with self._units.read() as transaction:
            hosts = self._hosts.list_hosts(include_retired=False, transaction=transaction)
            host_ids = [host.host_id for host in hosts]
            usage = self._hosts.usage_of(host_ids, transaction=transaction)
            under = self._runners.runners_under(host_ids, transaction=transaction)
            runners = self._runners.list_runners(include_retired=False, transaction=transaction)
        return consolidate(
            tenant_members(
                hosts, usage, under, runners, now=self._clock.now(), stale_after=self._usage_stale.threshold()
            )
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
    dependencies=[Depends(gate(Permission.FLEET_VIEW))],
)
@inject_sync
def list_subscriptions(loader: FromDishka[SubscriptionLoader]) -> ConsolidatedSubscriptionListResponse:
    """The tenant's subscriptions, consolidated by fingerprint: each live host's, oldest added first, then each live
    host-less runner's, by slug within an owner; retired hosts and runners are excluded. Not paged: a tenant has a
    handful of hosts and runners, and callers read the whole roster."""
    return ConsolidatedSubscriptionListResponse(subscriptions=[_entry_view(e) for e in loader.load()])
