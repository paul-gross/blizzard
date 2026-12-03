"""Resources acquired by a host process scope."""

from collections.abc import Iterator

from sqlalchemy import Engine

from blizzard.foundation.logging import get_logger
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.registry.interface import Lifetime, Registry, port
from blizzard.foundation.registry.scopes import ScopeValue, supply
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.foundation.store.factories import store_status_reader
from blizzard.foundation.store.readiness import ReadinessService
from blizzard.runner.config import RunnerConfig
from blizzard.runner.runtime import migration_runner
from blizzard.runner.store.errors import RunnerStoreErrorFactory
from blizzard.runner.store.scoped import RunnerStoreConnections


def open_engine(config: RunnerConfig, tracing: IPlatformTracing) -> Iterator[Engine]:
    engine = create_engine_from_url(config.db_url)
    try:
        tracing.instrument_engine(engine)
    except BaseException as failure:
        try:
            engine.dispose()
        except BaseException as cleanup:
            failure.add_note(f"disposing the engine after instrumentation also failed: {cleanup!r}")
        raise
    try:
        yield engine
    finally:
        engine.dispose()


def store_errors() -> RunnerStoreErrorFactory:
    return RunnerStoreErrorFactory(get_logger("blizzard.runner.store"))


def connections(engine: Engine, errors: RunnerStoreErrorFactory) -> RunnerStoreConnections:
    return RunnerStoreConnections(engine, errors)


def readiness(engine: Engine, config: RunnerConfig) -> ReadinessService:
    return ReadinessService(
        reader=store_status_reader(engine), expected_revision=migration_runner(config).script_head()
    )


def register(registry: Registry) -> None:
    registry.resource(open_engine, lifetime=Lifetime.PROCESS)
    registry.factory(store_errors, lifetime=Lifetime.PROCESS)
    registry.factory(connections, lifetime=Lifetime.PROCESS)
    registry.factory(readiness, lifetime=Lifetime.PROCESS)


def handed_engine(engine: Engine) -> ScopeValue[Engine]:
    """``engine`` as the scope value a graph that registers :func:`register_handed_engine` opens with."""
    return supply(port(Engine), engine)


def register_handed_engine(registry: Registry) -> None:
    """The host's connections and store errors over an engine its opener hands it, rather than one it opens."""
    registry.context(port(Engine), lifetime=Lifetime.PROCESS)
    registry.factory(store_errors, lifetime=Lifetime.PROCESS)
    registry.factory(connections, lifetime=Lifetime.PROCESS)
