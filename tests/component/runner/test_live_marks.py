"""A mark set on a running host (component tier): judged as it is written, and in force from the next pass."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support.host_files import TEST_RUNNER_ID
from tests.support.marks import PNG
from tests.support.seeded_host import seeded_host
from winter_fleet.foundation.marks import ICON_MAX_BYTES, icon_of
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.runner.app import HostedApp
from winter_fleet.runner.composition import HostProcess
from winter_fleet.runner.hub.client import IHostReportSource
from winter_fleet.runner.loop.step_passes import HostPassStepper
from winter_fleet.runner.marks.model import DeclaredMark, MarkSetting

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")

_HOST = "/api/host/settings"
_RUNNER = f"/runners/{TEST_RUNNER_ID}/api/settings"
_APPLY = "/api/host/settings/apply"


@dataclass
class _World:
    host: HostProcess
    app: HostedApp
    client: TestClient
    root: Path

    def edit(self, route: str, sets: dict[str, object] | None = None, unsets: list[str] | None = None) -> Any:
        revision = self.client.get(route).json()["revision"]
        body = {"set": sets or {}, "unset": unsets or []}
        return self.client.patch(route, headers={"If-Match": str(revision)}, json=body)

    def value(self, route: str, key: str) -> object:
        return next(row["value"] for row in self.client.get(route).json()["settings"] if row["key"] == key)

    def host_mark(self) -> DeclaredMark | None:
        """The mark the host's report declares after its next pass."""
        stepper = self.app.root.owner.resolver.get(HostPassStepper)
        assert stepper is not None
        assert stepper.request().outcome is SweepPassOutcome.COMPLETED
        return self.reported()

    def reported(self) -> DeclaredMark | None:
        return self.host.infrastructure.resolver.get(IHostReportSource).report().mark

    def runner_mark(self) -> MarkSetting:
        """The mark the runner's next tick declares."""
        return self.app.steppers[0]._context().config.mark  # pyright: ignore[reportPrivateUsage]

    def runner_reported(self) -> DeclaredMark | None:
        """The mark the runner's next registration states, ``None`` leaving it out."""
        context = self.app.steppers[0]._context()  # pyright: ignore[reportPrivateUsage]
        return context.marks.declared(context.config.runner_id, context.config.mark)


@pytest.fixture
def world(tmp_path: Path) -> Generator[_World]:
    (tmp_path / "a.png").write_bytes(PNG)
    with seeded_host(tmp_path) as (host, app), TestClient(app.app) as client:
        yield _World(host, app, client, tmp_path)


def test_a_hosts_mark_reaches_its_next_report_as_it_is_set_changed_and_unset(world: _World) -> None:
    assert world.host_mark() == DeclaredMark()
    assert world.edit(_HOST, {"mark.emoji": "#️⃣"}).status_code == 200
    assert world.host_mark() == DeclaredMark(emoji="#️⃣")
    assert world.edit(_HOST, {"mark.icon_file": "a.png"}, ["mark.emoji"]).status_code == 200
    assert world.host_mark() == DeclaredMark(icon=icon_of(PNG))
    assert world.edit(_HOST, unsets=["mark.icon_file"]).status_code == 200
    assert world.host_mark() == DeclaredMark()


def test_a_report_before_the_first_pass_declares_the_recorded_mark(tmp_path: Path) -> None:
    with seeded_host(tmp_path, top='[mark]\nemoji = "🔥"\n') as (host, _app):
        assert host.infrastructure.resolver.get(IHostReportSource).report().mark == DeclaredMark(emoji="🔥")


def test_a_runners_mark_reaches_its_next_tick_and_is_never_the_hosts(world: _World) -> None:
    assert world.edit(_HOST, {"mark.emoji": "🔥"}).status_code == 200
    assert world.runner_mark() == MarkSetting()
    assert world.edit(_RUNNER, {"mark.icon_file": "a.png"}).status_code == 200
    assert world.runner_mark() == MarkSetting(None, "a.png")
    assert world.edit(_RUNNER, {"mark.emoji": "🚀"}, ["mark.icon_file"]).status_code == 200
    assert world.runner_mark() == MarkSetting("🚀")


@pytest.mark.parametrize("route", [_HOST, _RUNNER], ids=["host", "runner"])
def test_a_write_setting_an_unusable_mark_is_refused_under_its_key(world: _World, route: str) -> None:
    (world.root / "mark.svg").write_text("<svg/>")
    (world.root / "big.png").write_bytes(PNG.ljust(ICON_MAX_BYTES + 1, b"\0"))
    assert world.edit(route, {"mark.icon_file": "a.png"}).status_code == 200

    for sets, keys in [
        ({"mark.icon_file": "mark.svg"}, {"mark.icon_file"}),
        ({"mark.icon_file": "big.png"}, {"mark.icon_file"}),
        ({"mark.icon_file": "gone.png"}, {"mark.icon_file"}),
        ({"mark.emoji": "🔥"}, {"mark.emoji", "mark.icon_file"}),
    ]:
        refused = world.edit(route, dict(sets))
        assert refused.status_code == 422, refused.text
        assert {error["key"] for error in refused.json()["errors"]} == keys
    refused = world.edit(route, {"mark.emoji": "ok"}, ["mark.icon_file"])
    assert {error["key"] for error in refused.json()["errors"]} == {"mark.emoji"}
    assert world.value(route, "mark.icon_file") == "a.png"


@pytest.mark.parametrize(
    ("route", "other"), [(_HOST, {"tick_seconds": 4}), (_RUNNER, {"agents": 3})], ids=["host", "runner"]
)
def test_an_image_gone_missing_refuses_no_other_write_and_only_leaves_the_mark_out(
    world: _World, route: str, other: dict[str, object]
) -> None:
    declared = world.host_mark if route == _HOST else world.runner_reported
    assert world.edit(route, {"mark.icon_file": "a.png"}).status_code == 200
    assert declared() == DeclaredMark(icon=icon_of(PNG))
    (world.root / "a.png").unlink()
    assert world.edit(route, other).status_code == 200
    assert declared() is None


def test_an_apply_judges_only_the_images_it_moves(world: _World) -> None:
    def apply(host_file: str, runner_file: str, agents: int) -> Any:
        runner = {"id": TEST_RUNNER_ID, "agents": agents, "mark": {"icon_file": runner_file}}
        return world.client.post(_APPLY, json={"mark": {"icon_file": host_file}, "runner": [runner]})

    for files, kind in ((("gone.png", "a.png"), "host"), (("a.png", "gone.png"), "runner")):
        refused = apply(*files, 2)
        assert refused.status_code == 422, refused.text
        assert refused.json()["record_kind"] == kind
        assert [error["key"] for error in refused.json()["errors"]] == ["mark.icon_file"]
    assert world.value(_HOST, "mark.icon_file") is None

    assert apply("a.png", "a.png", 2).status_code == 200
    (world.root / "a.png").unlink()
    assert apply("a.png", "a.png", 3).status_code == 200
