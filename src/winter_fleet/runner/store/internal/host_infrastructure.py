"""The providers of what a host process scope acquires: its store engine, store errors, unbound connections and status
reader (package-private)."""

from collections.abc import Iterator

from sqlalchemy import Engine

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.factories import store_status_reader
from winter_fleet.foundation.store.status import IStoreStatusReader
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.scoped import RunnerStoreConnections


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
    return RunnerStoreErrorFactory(get_logger("winter_fleet.runner.store"))


def connections(engine: Engine, errors: RunnerStoreErrorFactory) -> RunnerStoreConnections:
    return RunnerStoreConnections(engine, errors)


def status_reader(engine: Engine) -> IStoreStatusReader:
    return store_status_reader(engine)
