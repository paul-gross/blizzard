"""``runner host``'s start opens the store twice, in order: its seed root, closed once the host's record is seeded,
then the hosted root that seeds its runners and serves — the one engine that serves, built and disposed once."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from blizzard.cli.main import blizzard
from blizzard.foundation.platform_tracing.handle import IPlatformTracing
from blizzard.runner.cli import runtime as runner_runtime
from blizzard.runner.composition import HostProcess, build_host_process
from blizzard.runner.config import ENV_TICK_SECONDS, RunnerConfig
from blizzard.runner.store import wiring as store_wiring
from tests.support.runner_init_fakes import init_runner


def _started_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], str]:
    """Start the host ``runner init`` scaffolds, served by nothing; return each engine built and disposed through a
    root, and the hosted root's opening, in order, and the start's output."""
    runner = init_runner()
    root = tmp_path / "runner"
    assert runner.invoke(blizzard, ["runner", "init", str(root)]).exit_code == 0
    events: list[str] = []
    original_open = store_wiring.open_engine

    def open_engine(config: RunnerConfig, tracing: IPlatformTracing) -> Iterator[Engine]:
        opened = original_open(config, tracing)
        engine = next(opened)
        events.append("engine built")
        try:
            yield engine
        finally:
            next(opened, None)
            events.append("engine disposed")

    def hosted_root(*args: Any, **kwargs: Any) -> HostProcess:
        events.append("hosted root")
        return build_host_process(*args, **kwargs)

    def served(*args: object, **kwargs: object) -> None:
        events.append("served")

    monkeypatch.setattr(store_wiring, "open_engine", open_engine)
    monkeypatch.setattr(runner_runtime, "_serve_host", served)
    collaborators = replace(
        runner_runtime.InitCollaborators(runner.hub.clients, runner.hub.host_clients, runner.sessions),
        build_host_process=hosted_root,
    )
    result = runner.invoke(blizzard, ["runner", "host", "--dir", str(root), "--port", "0"], obj=collaborators)
    assert result.exit_code == 0, result.output
    return events, result.output


def test_a_started_host_builds_and_disposes_one_hosted_root_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, _ = _started_host(tmp_path, monkeypatch)

    hosted = events[events.index("hosted root") :]
    assert hosted == ["hosted root", "engine built", "served", "engine disposed"]


def test_the_seed_roots_engine_is_disposed_before_the_hosted_roots_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, _ = _started_host(tmp_path, monkeypatch)

    assert events[: events.index("hosted root")] == ["engine built", "engine disposed"]


def test_a_start_seeds_the_deprecated_tick_variable_and_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_TICK_SECONDS, "7")

    _, output = _started_host(tmp_path, monkeypatch)

    assert (
        f"warning: {ENV_TICK_SECONDS} is deprecated; seeded as tick_seconds = 7.0 because neither the store nor the "
        "host file states one — unset it"
    ) in output
