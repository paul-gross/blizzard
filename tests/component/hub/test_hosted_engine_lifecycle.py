"""Hosted composition releases its SQLite pool before suite teardown."""

import sqlite3
import sys
import threading
from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from tests.support.config_inputs import build_hosted_hub_app, hosted_engine, hub_local_inputs, init_hub
from tests.support.open_file_guard import inspect
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.clock import FixedClock, IClock
from winter_fleet.foundation.platform_tracing import handle as tracing_handle
from winter_fleet.foundation.platform_tracing.handle import DisabledPlatformTracing, IPlatformTracing
from winter_fleet.hub import app as hub_app
from winter_fleet.hub import composition as hub_composition
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.cli import local_collaborators, local_root
from winter_fleet.hub.cli import runtime as hub_cli
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.delivery import flow_driver
from winter_fleet.hub.delivery.action_loop import ActionLoop
from winter_fleet.hub.domain.runners.version_window import VersionWindow
from winter_fleet.hub.process_root import HubProcess
from winter_fleet.hub.settings.graph import HubSettingsGraph
from winter_fleet.hub.store.errors import HubStoreConnections


def _pooled_connection(engine: Engine) -> sqlite3.Connection:
    with engine.connect() as connection:
        raw = connection.connection.driver_connection
    assert isinstance(raw, sqlite3.Connection)
    return raw


def _assert_closed(raw: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        raw.execute("SELECT 1")


class _FlowIntervalReads:
    """The flow driver's interval reads, held across the lifespan and joined after it.

    The driver detaches each read from lifespan shutdown, so one may still hold a pooled connection when the host
    disposes its borrowed engine. A host whose engine a test inspects afterwards serves through :meth:`serving`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._original = flow_driver._start_interval_read  # pyright: ignore[reportPrivateUsage]
        self._reads: list[threading.Event] = []
        self._started = threading.Event()
        self._release = threading.Event()
        monkeypatch.setattr(flow_driver, "_start_interval_read", self._start)

    def _start(self, read: Any) -> Any:
        finished = threading.Event()
        self._reads.append(finished)

        def tracked() -> float:
            try:
                self._started.set()
                assert self._release.wait(10), "flow interval read was not released"
                return read()
            finally:
                finished.set()

        return self._original(tracked)

    @contextmanager
    def serving(self, app: FastAPI) -> Generator[None]:
        """Run ``app``'s lifespan, returning only once every read has given its connection back."""
        try:
            with TestClient(app):
                assert self._started.wait(10), "flow interval read did not start"
                yield
        finally:
            self._release.set()
            for finished in self._reads:
                assert finished.wait(10), "flow interval read did not finish"


def test_lifespan_releases_engine(tmp_path: Path) -> None:
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    with TestClient(app):
        raw = _pooled_connection(hosted_engine(app))
    _assert_closed(raw)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="requires /proc/self/fd")
@pytest.mark.parametrize("fail_startup", [False, True])
def test_lifespan_releases_sqlite_file_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_startup: bool
) -> None:
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    database = hosted_engine(app).url.database
    assert database is not None
    path = Path(database).resolve()
    paths = {path, Path(f"{path}-wal"), Path(f"{path}-shm")}
    _pooled_connection(hosted_engine(app))
    assert inspect(None, paths)

    if fail_startup:

        def fail(_app: object) -> None:
            raise RuntimeError("startup failed")

        monkeypatch.setattr(hub_app.Sweep, "all", fail)
        with pytest.raises(RuntimeError, match="startup failed"), TestClient(app):
            pass
    else:
        with TestClient(app):
            assert inspect(None, paths)
    assert inspect(None, paths) == []


def test_failed_startup_releases_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    raw = _pooled_connection(hosted_engine(app))

    def fail(_app: object) -> None:
        raise RuntimeError("startup failed")

    monkeypatch.setattr(hub_app.Sweep, "all", fail)
    with pytest.raises(RuntimeError, match="startup failed"), TestClient(app):
        pass
    _assert_closed(raw)


def test_partial_startup_joins_started_sweep_before_disposal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    raw = _pooled_connection(hosted_engine(app))
    finished: list[bool] = []

    class Sweep:
        async def run(self) -> None:
            await app.state.shutdown.wait()
            raw.execute("SELECT 1")
            finished.append(True)

    def sweeps(_app: object) -> Iterator[Sweep]:
        yield Sweep()
        raise RuntimeError("partial startup")

    monkeypatch.setattr(hub_app.Sweep, "all", sweeps)
    with pytest.raises(RuntimeError, match="partial startup"), TestClient(app):
        pass
    assert finished == [True]
    _assert_closed(raw)


def test_failed_shutdown_releases_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: list[bool] = []
    original_stop = ActionLoop.stop

    def stop(loop: ActionLoop) -> None:
        stopped.append(True)
        original_stop(loop)

    def fail() -> None:
        raise RuntimeError("shutdown failed")

    monkeypatch.setattr(ActionLoop, "stop", stop)
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    # The hosted hub's own tenant scopes fail to close at its shutdown.
    monkeypatch.setattr(app.state.hub_process.tenants, "close", fail)
    raw = _pooled_connection(hosted_engine(app))
    with pytest.raises(RuntimeError, match="shutdown failed"), TestClient(app):
        pass
    assert stopped
    _assert_closed(raw)


def test_failed_sweep_joins_other_sweeps_before_disposal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = build_hosted_hub_app(init_hub(tmp_path / "hub"))
    raw = _pooled_connection(hosted_engine(app))
    finished: list[bool] = []

    class WaitingSweep:
        async def run(self) -> None:
            await app.state.shutdown.wait()
            raw.execute("SELECT 1")
            finished.append(True)

    class FailingSweep:
        async def run(self) -> None:
            await app.state.shutdown.wait()
            raise RuntimeError("sweep failed")

    def sweeps(_app: object) -> list[WaitingSweep | FailingSweep]:
        return [WaitingSweep(), FailingSweep()]

    monkeypatch.setattr(hub_app.Sweep, "all", sweeps)
    with pytest.raises(RuntimeError, match="sweep failed"), TestClient(app):
        pass
    assert finished == [True]
    _assert_closed(raw)


def test_failed_construction_releases_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = init_hub(tmp_path / "hub")
    original = hub_composition.open_hub_engine
    connections: list[sqlite3.Connection] = []
    paths: set[Path] = set()

    def open_engine(url: str) -> Engine:
        engine = original(url)
        connections.append(_pooled_connection(engine))
        assert engine.url.database is not None
        path = Path(engine.url.database).resolve()
        paths.update({path, Path(f"{path}-wal"), Path(f"{path}-shm")})
        if sys.platform.startswith("linux"):
            assert inspect(None, paths)
        return engine

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("construction failed")

    monkeypatch.setattr(hub_composition, "open_hub_engine", open_engine)
    monkeypatch.setattr(hub_app, "open_store_backed", fail)
    with pytest.raises(RuntimeError, match="construction failed"):
        build_hosted_hub_app(config)
    _assert_closed(connections[0])
    assert inspect(None, paths) == []


@pytest.mark.parametrize("caller_owned", [False, True])
@pytest.mark.parametrize("fail_open", [False, True])
def test_failed_construction_shuts_down_only_owned_tracing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller_owned: bool, fail_open: bool
) -> None:
    class Tracing(DisabledPlatformTracing):
        def __init__(self) -> None:
            super().__init__()
            self.shutdown_timeouts: list[float] = []

        def shutdown(self, timeout: float) -> None:
            self.shutdown_timeouts.append(timeout)

    config = init_hub(tmp_path / "hub")
    tracing = Tracing()

    def build_tracing(*args: object, **kwargs: object) -> Tracing:
        return tracing

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("construction failed")

    monkeypatch.setattr(tracing_handle, "build_platform_tracing", build_tracing)
    monkeypatch.setattr(
        hub_composition if fail_open else hub_app, "open_hub_engine" if fail_open else "open_store_backed", fail
    )
    with pytest.raises(RuntimeError, match="construction failed"):
        build_hosted_hub_app(config, platform_tracing=tracing if caller_owned else None)
    assert tracing.shutdown_timeouts == ([] if caller_owned else [hub_app.PLATFORM_TRACING_SHUTDOWN_SECONDS])


def test_late_construction_failure_stops_services_before_disposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path / "hub")
    original_open = hub_composition.open_hub_engine
    original_stop = ActionLoop.stop
    connections: list[sqlite3.Connection] = []
    stopped: list[bool] = []

    def open_engine(url: str) -> Engine:
        engine = original_open(url)
        connections.append(_pooled_connection(engine))
        return engine

    def stop(loop: ActionLoop) -> None:
        connections[0].execute("SELECT 1")
        original_stop(loop)
        stopped.append(True)

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("late construction failure")

    monkeypatch.setattr(hub_composition, "open_hub_engine", open_engine)
    monkeypatch.setattr(ActionLoop, "stop", stop)
    monkeypatch.setattr(hub_app, "create_app", fail)
    with pytest.raises(RuntimeError, match="late construction failure"):
        build_hosted_hub_app(config)
    assert stopped == [True]
    _assert_closed(connections[0])


def test_cli_failure_before_lifespan_closes_hosted_resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "hub"
    init_hub(root)
    original_build = hub_cli.build_hosted_app
    pooled_connections: list[sqlite3.Connection] = []
    stopped: list[bool] = []
    original_stop = ActionLoop.stop

    def build(
        config: HubConfig,
        *,
        version_window: VersionWindow,
        settings: HubSettingsGraph,
        clock: IClock,
        engine: Engine,
        connections: HubStoreConnections,
        platform_tracing: IPlatformTracing,
        environ: Mapping[str, str],
        oauth_http_client: httpx2.Client | None = None,
    ) -> FastAPI:
        app = original_build(
            config,
            version_window=version_window,
            settings=settings,
            clock=clock,
            engine=engine,
            connections=connections,
            platform_tracing=platform_tracing,
            environ=environ,
            oauth_http_client=oauth_http_client,
        )
        pooled_connections.append(_pooled_connection(engine))
        app.state.hub_process.resolver.get(ActionLoop).start()
        return app

    def stop(loop: ActionLoop) -> None:
        pooled_connections[0].execute("SELECT 1")
        original_stop(loop)
        stopped.append(True)

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("server construction failed")

    monkeypatch.setattr(hub_cli, "build_hosted_app", build)
    monkeypatch.setattr(hub_cli, "build_early_shutdown_server", fail)
    monkeypatch.setattr(ActionLoop, "stop", stop)
    result = CliRunner().invoke(blizzard, ["hub", "host", "--dir", str(root), "--port", "0"])
    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == "server construction failed"
    assert stopped == [True]
    _assert_closed(pooled_connections[0])


def test_borrowed_oauth_client_remains_open(tmp_path: Path) -> None:
    with httpx2.Client() as client:
        app = build_hosted_hub_app(init_hub(tmp_path / "hub"), oauth_http_client=client)
        with TestClient(app):
            pass
        assert not client.is_closed


@pytest.mark.parametrize("fail_construction", [False, True])
def test_owned_oauth_client_closes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_construction: bool) -> None:
    config = init_hub(tmp_path / "hub")
    original_client = httpx2.Client
    clients: list[httpx2.Client] = []

    def client(*, timeout: float) -> httpx2.Client:
        result = original_client(timeout=timeout)
        clients.append(result)
        return result

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("instrumentation failed")

    monkeypatch.setattr(hub_app.httpx2, "Client", client)
    if fail_construction:
        monkeypatch.setattr(hub_app, "build_flow_driver", fail)
        with pytest.raises(RuntimeError, match="instrumentation failed"):
            build_hosted_hub_app(config)
    else:
        app = build_hosted_hub_app(config)
        with TestClient(app):
            assert not clients[0].is_closed
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("phase", ["acquire", "seed", "bind", "construct", "serve"])
def test_host_failure_releases_resources_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    from winter_fleet.hub.settings.service import HubSettingsAuthoring

    root = tmp_path / "hub"
    init_hub(root)
    events: list[str] = []
    connections: list[sqlite3.Connection] = []
    original_open = hub_cli.open_hub_store
    original_stop = ActionLoop.stop

    class Tracing(DisabledPlatformTracing):
        def shutdown(self, timeout: float) -> None:
            events.append("tracing")

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"{phase} failed")

    def tracing(*args: object, **kwargs: object) -> Tracing:
        return Tracing()

    def ignore_signal(*args: object) -> None:
        pass

    def open_store(url: str, tracing: IPlatformTracing) -> tuple[Engine, HubStoreConnections]:
        if phase == "acquire":
            fail()
        engine, store_connections = original_open(url, tracing)
        connections.append(_pooled_connection(engine))
        dispose = engine.dispose

        def close() -> None:
            events.append("dispose")
            dispose()

        monkeypatch.setattr(engine, "dispose", close)
        return engine, store_connections

    def stop(loop: ActionLoop) -> None:
        connections[0].execute("SELECT 1")
        original_stop(loop)
        events.append("stop")

    monkeypatch.setattr(hub_cli, "build_platform_tracing", tracing)
    monkeypatch.setattr(hub_cli, "open_hub_store", open_store)
    monkeypatch.setattr(ActionLoop, "stop", stop)
    if phase == "seed":
        monkeypatch.setattr(HubSettingsAuthoring, "seed", fail)
    elif phase == "bind":
        monkeypatch.setattr(hub_cli, "bound_tcp", fail)
    elif phase == "construct":
        monkeypatch.setattr(hub_app, "create_app", fail)
    elif phase == "serve":
        interval_reads = _FlowIntervalReads(monkeypatch)

        class Server:
            def run(self, *, sockets: object) -> None:
                with interval_reads.serving(apps[0]):
                    connections[0].execute("SELECT 1")
                    events.append("user")
                events.append("lifespan finished")
                fail()

        apps: list[FastAPI] = []

        def server(app: FastAPI, **kwargs: object) -> Server:
            apps.append(app)
            return Server()

        monkeypatch.setattr(hub_cli, "build_early_shutdown_server", server)
        monkeypatch.setattr(hub_cli.signal, "signal", ignore_signal)

    result = CliRunner().invoke(blizzard, ["hub", "host", "--dir", str(root), "--port", "0"])
    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == f"{phase} failed"
    if phase == "acquire":
        assert events == ["tracing"]
        assert not connections
    else:
        assert events[-2:] == ["dispose", "tracing"]
        assert len(connections) == 1
        _assert_closed(connections[0])
        if phase == "construct":
            assert events == ["stop", "dispose", "tracing"]
        elif phase == "serve":
            assert events == ["user", "stop", "lifespan finished", "dispose", "tracing"]
        else:
            assert events == ["dispose", "tracing"]


@pytest.mark.parametrize("fail_startup", [False, True])
def test_host_builds_and_disposes_each_process_resource_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_startup: bool
) -> None:
    root = tmp_path / "hub"
    init_hub(root)
    built: list[str] = []
    released: list[str] = []
    original_open = hub_cli.open_hub_store
    original_settings = hub_cli.build_hub_settings
    original_root = hub_app.open_store_backed
    original_close = HubProcess.close
    interval_reads = _FlowIntervalReads(monkeypatch)

    class Tracing(DisabledPlatformTracing):
        def shutdown(self, timeout: float) -> None:
            released.append("tracing")

    def tracing(*args: object, **kwargs: object) -> Tracing:
        built.append("tracing")
        return Tracing()

    def open_store(url: str, platform_tracing: IPlatformTracing) -> tuple[Engine, HubStoreConnections]:
        built.append("engine")
        engine, connections = original_open(url, platform_tracing)
        dispose = engine.dispose

        def disposed() -> None:
            released.append("engine")
            dispose()

        monkeypatch.setattr(engine, "dispose", disposed)
        return engine, connections

    def settings(*args: Any, **kwargs: Any) -> HubSettingsGraph:
        built.append("settings")
        return original_settings(*args, **kwargs)

    def hub_root(*args: Any, **kwargs: Any) -> HubProcess:
        built.append("root")
        return original_root(*args, **kwargs)

    def close(process: HubProcess) -> None:
        released.append("root")
        original_close(process)

    def command_container(*args: object, **kwargs: object) -> None:
        raise AssertionError("hub host opened a command container beside the hosted root")

    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("startup failed")

    class Server:
        def __init__(self, app: FastAPI) -> None:
            self._app = app

        def run(self, *, sockets: object) -> None:
            with interval_reads.serving(self._app):
                pass

    def server(app: FastAPI, **kwargs: object) -> Server:
        return Server(app)

    def ignore_signal(*args: object) -> None:
        pass

    monkeypatch.setattr(hub_cli, "build_platform_tracing", tracing)
    monkeypatch.setattr(hub_cli, "open_hub_store", open_store)
    monkeypatch.setattr(hub_cli, "build_hub_settings", settings)
    monkeypatch.setattr(hub_app, "open_store_backed", hub_root)
    monkeypatch.setattr(HubProcess, "close", close)
    monkeypatch.setattr(local_root, "local_root", command_container)
    monkeypatch.setattr(hub_cli, "build_early_shutdown_server", server)
    monkeypatch.setattr(hub_cli.signal, "signal", ignore_signal)
    if fail_startup:
        monkeypatch.setattr(hub_app.Sweep, "all", fail)

    result = CliRunner().invoke(blizzard, ["hub", "host", "--dir", str(root), "--port", "0"])

    if fail_startup:
        assert str(result.exception) == "startup failed"
    else:
        assert result.exit_code == 0, repr(result.exception)
    assert built == ["tracing", "engine", "settings", "root"]
    assert released == ["root", "engine", "tracing"]


def test_host_serves_on_the_carriers_environment_and_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "hub"
    init_hub(root)
    clock = FixedClock(datetime(2026, 10, 6, 9, 0, tzinfo=UTC))
    environ = {"BZ_CARRIED_MARKER": "carried"}
    lent: list[tuple[IClock, Mapping[str, str]]] = []

    def build(*args: object, clock: IClock, environ: Mapping[str, str], **kwargs: object) -> FastAPI:
        lent.append((clock, environ))
        raise RuntimeError("stop at the hosted build")

    monkeypatch.setattr(hub_cli, "build_hosted_app", build)
    result = CliRunner().invoke(
        hub_group, ["host", "--dir", str(root), "--port", "0"], obj=hub_local_inputs(environ, clock=clock)
    )

    assert str(result.exception) == "stop at the hosted build"
    assert lent == [(clock, environ)]


def test_a_host_refused_by_its_config_chooses_no_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLIZZARD_CLOCK", "controlled")
    monkeypatch.delenv("BLIZZARD_CLOCK_FENCE", raising=False)
    chosen: list[object] = []
    monkeypatch.setattr(local_collaborators, "resolve_clock", chosen.append)

    result = CliRunner().invoke(blizzard, ["hub", "host", "--dir", str(tmp_path / "absent")])

    assert result.exit_code == 1, result.output
    assert chosen == []
