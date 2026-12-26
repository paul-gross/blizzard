"""The hub's event brokers: ``TenantBrokers`` owned once for the process, each tenant's broker over it, and the
event log's live publisher the broker answers to.

A tenant's ``EventBroker`` is a resource of its scope whose finalizer drops the broker, so closing the tenant ends every
stream open on it."""

from __future__ import annotations

from collections.abc import Iterator

from winter_fleet.foundation.registry.interface import Lifetime, Registry, port
from winter_fleet.hub.auth.grants import IReachListener
from winter_fleet.hub.domain.chunk.ports.events import IEventLogPublisher
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.hub.events.brokers import TenantBrokers
from winter_fleet.hub.tenancy import StoreScope


def register(registry: Registry) -> None:
    """Declare ``TenantBrokers`` at the process, told of every change to a person's reach, the tenant's ``EventBroker``
    over it, and the broker as the tenant's event-log publisher."""
    brokers = registry.service(TenantBrokers, lifetime=Lifetime.PROCESS)
    registry.alias(port(IReachListener), brokers)
    registry.resource(_open_broker, lifetime=Lifetime.TENANT)
    registry.factory(event_log_publisher, lifetime=Lifetime.TENANT)


def event_log_publisher(events: EventBroker) -> IEventLogPublisher:
    """The live half of recording an event: the tenant's broker."""
    return events


def _open_broker(brokers: TenantBrokers, scope: StoreScope) -> Iterator[EventBroker]:
    broker = brokers.for_tenant(scope.tenant)
    try:
        yield broker
    finally:
        brokers.drop(scope.tenant)
