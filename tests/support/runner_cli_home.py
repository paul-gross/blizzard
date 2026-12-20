"""Helpers for the runner status cli tests, shared with other test modules."""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI

from tests.support.config_inputs import load_host_config
from tests.support.host_files import declare_test_workspace, load_runner_config
from tests.support.runner_client import runner_service
from tests.support.runner_fakes import SqlAlchemyRunnerStore, runner_store_errors
from tests.support.runner_init_fakes import init_runner
from tests.support.standalone import open_standalone_of
from winter_fleet.foundation.registry.interface import ServiceAbsent
from winter_fleet.foundation.registry.scopes import OwnedChild, Resolver
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.api.wiring import HostRunnerRegistry
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.daemon import RunnerDaemon
from winter_fleet.runner.hub.identity import IdentityVerdictHolder, RunnerIdentity
from winter_fleet.runner.listeners import Listeners, Uds
from winter_fleet.runner.tracing.status import LeaseTraceStatusReader

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store(root: Path, runner_id: str | None = None) -> SqlAlchemyRunnerStore:
    """The host's store, bound to ``runner_id`` — by default the runner its host file configures."""
    config = load_runner_config(root)
    return SqlAlchemyRunnerStore(
        create_engine_from_url(config.db_url), runner_store_errors(), runner_id=runner_id or config.runner_id
    )


def registered_store(root: Path) -> SqlAlchemyRunnerStore:
    """The store with an identity row recorded — the local API reads only a registered runner's rows."""
    store = _store(root)
    store.record_runner_identity(
        RunnerIdentity(runner_id=store.connections.runner_id or "", runner_name="runner-local", registered_at=_NOW)
    )
    return store


def _edit_host_file(root: Path, old: str, new: str) -> None:  # pyright: ignore[reportUnusedFunction]
    """Replace ``old`` with ``new`` in the host directory's host file, which must hold it."""
    path = root / "blizzard-host.toml"
    text = path.read_text()
    assert old in text, f"{old!r} is not in the scaffolded host file:\n{text}"
    path.write_text(text.replace(old, new))


def init_runner_home(tmp_path: Path) -> Path:
    root = tmp_path / "runner"
    result = init_runner().invoke(runner_group, ["init", str(root)])
    assert result.exit_code == 0, result.output
    # These fixtures seed winter-style /ws/e* workdirs, rather than the basic provider's per-chunk folders, so the
    # workspace the scaffolded runner binds is declared on the winter provider and takeover cwd stays /ws/e*.
    declare_test_workspace(root, provider="winter")
    return root


class _NoTraceStatus:
    """A runner child's resolver without its trace status reader, every other service the child's own."""

    def __init__(self, resolver: Resolver) -> None:
        self._resolver = resolver

    def get(self, dependency_type: Any, component: str | None = "") -> Any:
        if dependency_type is LeaseTraceStatusReader:
            raise ServiceAbsent("trace status reader")
        return self._resolver.get(dependency_type, component)


def _withhold_trace_status(app: FastAPI) -> None:
    registry: HostRunnerRegistry = app.state.host_resolver.get(HostRunnerRegistry)
    (served,) = registry.served
    assert served.child is not None
    child = cast("OwnedChild", SimpleNamespace(resolver=_NoTraceStatus(served.child.resolver)))
    registry.serve(replace(served, child=child))


@contextmanager
def serve_local_api(
    root: Path,
    *,
    trace_status: bool = True,
    refusing: tuple[str, str] | None = None,
    version_refused: str | None = None,
) -> Generator[tuple[Path, str]]:
    config = load_runner_config(root, port=0)
    host_config = load_host_config(root)
    app = build_hosted_app(config, open_standalone_of(config, host_config=host_config)).app
    if refusing is not None:  # (store runner, token runner): the verdict the loop's check would hold
        runner_service(app, IdentityVerdictHolder).record(
            IdentityState.MISMATCHED,
            store_runner_id=refusing[0],
            token_runner_id=refusing[1],
            checked_at=datetime(2026, 7, 16, 12, 0, tzinfo=UTC),
        )
    if version_refused is not None:
        runner_service(app, IdentityVerdictHolder).refuse_version(version_refused)
    if not trace_status:
        _withhold_trace_status(app)  # `GET /api/traces/status` then refuses with a 503
    sockets = Listeners.of(config).bound()
    tcp_url = f"http://{sockets[1].getsockname()[0]}:{sockets[1].getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=lambda: server.run(sockets=sockets), daemon=True)
    thread.start()
    try:
        _await_socket(config.socket_path)
        yield config.socket_path, tcp_url
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        Uds(config.socket_path).unlink()


def _await_socket(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    transport = httpx2.HTTPTransport(uds=str(path))
    with httpx2.Client(transport=transport, base_url="http://runner") as client:
        while time.monotonic() < deadline:
            try:
                if client.get("/api/health").status_code == 200:
                    return
            except httpx2.HTTPError:
                pass
            time.sleep(0.05)
    raise AssertionError(f"runner local API never came up on {path}")


def host_of(items: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch, paths: list[str]) -> None:
    """Every verb reaches a mock host whose runner list is ``items`` and which answers any other call as runner ``beta``."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/host/runners":
            return httpx2.Response(200, json={"items": items})
        return httpx2.Response(
            200,
            json={
                "runner_name": "beta",
                "runner_id": "rn_b",
                "local_paused": False,
                "hub_paused": False,
                "paused": False,
            },
        )

    def reach(
        cls: type[RunnerDaemon], verb: str, _dir: str, _url: str | None, _trace: object, runner: str | None = None
    ) -> RunnerDaemon:
        client = httpx2.Client(transport=httpx2.MockTransport(answer), base_url="http://host")
        return RunnerDaemon(verb, client, "host", runner)

    monkeypatch.setattr(RunnerDaemon, "reach", classmethod(reach))


TWO_RUNNERS: list[dict[str, object]] = [
    {"runner_id": "rn_a", "name": "alpha", "state": "serving", "served": True, "halted_reasons": []},
    {"runner_id": "rn_b", "name": "beta", "state": "serving", "served": True, "halted_reasons": []},
]
