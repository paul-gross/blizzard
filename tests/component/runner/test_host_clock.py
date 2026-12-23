"""The runner host on the controlled clock (component tier): the fence decides the clock once at the root, every runner
shares it, and the fenced host serves the clock routes the unfenced host answers 404 to."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.composed_host import config_of, host_get, open_host, runner_get
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import migrated_store_at
from tests.support.standalone import standalone_runner
from winter_fleet.foundation.clock import ControlledClock, IClock, SystemClock
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_root import OpenedHost

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")

_RUNNERS = ("rn_a", "rn_b")
_FENCED = {"BLIZZARD_CLOCK": "controlled", "BLIZZARD_CLOCK_FENCE": "1"}


def _config(tmp_path: Path) -> RunnerConfig:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    return config


def _host(tmp_path: Path, environ: Mapping[str, str]) -> OpenedHost:
    config = _config(tmp_path)
    return open_host(
        host_config_of(config),
        [BuiltRunner(rid, dataclasses.replace(config, runner_id=rid)) for rid in _RUNNERS],
        environ=environ,
    )


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"BLIZZARD_CLOCK": "controlled"},
        {"BLIZZARD_CLOCK_FENCE": "1"},
        {"BLIZZARD_CLOCK": "controlled", "BLIZZARD_CLOCK_FENCE": "true"},
    ],
)
def test_an_unfenced_host_runs_on_the_system_clock_and_has_no_clock_route(
    tmp_path: Path, environ: Mapping[str, str]
) -> None:
    opened = _host(tmp_path, environ)
    host = opened.host
    hosted = build_hosted_app(config_of(opened.runners[0]), opened)
    try:
        assert isinstance(host_get(host, IClock), SystemClock)
        with TestClient(hosted.app) as client:
            assert client.get("/api/host/clock").status_code == 404
            # A POST to any unmounted path meets the served shell's static mount, so the unfenced answer is
            # whatever an unknown route answers.
            unknown = client.post("/api/host/no-such-route", json={})
            assert client.post("/api/host/clock", json={"advance_seconds": 1}).status_code == unknown.status_code
    finally:
        hosted.close()
        opened.close()


def test_a_fenced_host_shares_one_controlled_clock_across_its_runners_and_its_routes(tmp_path: Path) -> None:
    opened = _host(tmp_path, _FENCED)
    host = opened.host
    hosted = build_hosted_app(config_of(opened.runners[0]), opened)
    try:
        assert isinstance(host_get(host, IClock), ControlledClock)
        assert all(runner_get(runner, IClock) is host_get(host, IClock) for runner in opened.runners)
        with TestClient(hosted.app) as client:
            before = client.get("/api/host/clock").json()["now"]
            moved = client.post("/api/host/clock", json={"advance_seconds": 3600})
            assert moved.status_code == 200
            assert moved.json()["previous"] == before
            hour = datetime.fromisoformat(moved.json()["now"]) - datetime.fromisoformat(before)
            assert hour == timedelta(hours=1)
            assert client.get("/api/host/clock").json()["now"] == moved.json()["now"]

            host_tick = client.post("/api/host/ticks").json()["started_at"]
            assert host_tick == moved.json()["now"]
            for rid in _RUNNERS:
                assert client.post(f"/runners/{rid}/api/ticks").json()["started_at"] == moved.json()["now"]
    finally:
        hosted.close()
        opened.close()


def test_the_clock_routes_set_forward_and_refuse_the_rest(tmp_path: Path) -> None:
    opened = _host(tmp_path, _FENCED)
    hosted = build_hosted_app(config_of(opened.runners[0]), opened)
    try:
        with TestClient(hosted.app) as client:
            now = datetime.fromisoformat(client.get("/api/host/clock").json()["now"])
            later = (now + timedelta(days=1)).astimezone(UTC).isoformat()
            ok = client.post("/api/host/clock", json={"to": later})
            assert ok.status_code == 200
            assert datetime.fromisoformat(ok.json()["now"]) == datetime.fromisoformat(later)

            back = client.post("/api/host/clock", json={"to": now.isoformat()})
            assert back.status_code == 409
            assert back.json() == {"code": "clock_backwards"}

            assert client.post("/api/host/clock", json={}).status_code == 422
            both = {"to": later, "advance_seconds": 1}
            assert client.post("/api/host/clock", json=both).status_code == 422
            assert client.post("/api/host/clock", json={"to": "2030-01-01T00:00:00"}).status_code == 422
            assert client.post("/api/host/clock", json={"advance_seconds": -1}).status_code == 422
            assert client.post("/api/host/clock", json={"advance_seconds": 1e300}).status_code == 422
            for value in ("NaN", "Infinity", "-Infinity"):
                response = client.post(
                    "/api/host/clock",
                    content=f'{{"advance_seconds": {value}}}',
                    headers={"content-type": "application/json"},
                )
                assert response.status_code == 422
                assert client.get("/api/host/clock").json()["now"] == ok.json()["now"]
    finally:
        hosted.close()
        opened.close()


def test_a_runner_process_ignores_the_fence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _FENCED.items():
        monkeypatch.setenv(key, value)
    runner = standalone_runner(_config(tmp_path), runner_id="rn_a")
    try:
        assert isinstance(runner.get(IClock), SystemClock)
    finally:
        runner.close()
