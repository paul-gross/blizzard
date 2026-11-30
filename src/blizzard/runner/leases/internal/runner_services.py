"""A runner's ask service, publishing over its runner's events."""

from blizzard.foundation.clock import IClock
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.leases.asks import AskService, IWriteAskRepository


def ask_service(store: IWriteAskRepository, clock: IClock, events: IRunnerEventPublisher | None) -> AskService:
    return AskService(store, clock, events=events)
