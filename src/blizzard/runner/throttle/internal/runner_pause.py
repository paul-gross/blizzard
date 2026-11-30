"""A runner's pause service, publishing over its runner's events."""

from blizzard.foundation.clock import IClock
from blizzard.runner.events.publisher import IRunnerEventPublisher
from blizzard.runner.throttle.pause import IWritePauseRepository, PauseService


def pause_service(store: IWritePauseRepository, clock: IClock, events: IRunnerEventPublisher | None) -> PauseService:
    return PauseService(store, clock, events=events)
