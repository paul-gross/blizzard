"""The providers of what a host process scope acquires: its store engine, store errors, unbound connections and status
reader (package-private)."""

from collections.abc import Iterator

from sqlalchemy import Engine

from blizzard.foundation.logging import get_logger
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.foundation.store.factories import store_status_reader
from blizzard.foundation.store.status import IStoreStatusReader
from blizzard.runner.config import RunnerConfig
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


def status_reader(engine: Engine) -> IStoreStatusReader:
    return store_status_reader(engine)
