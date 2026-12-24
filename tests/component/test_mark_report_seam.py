"""A runner's and a host's mark, from the daemon's reports to a real hub's reads (component tier)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from tests.support.marks import PNG, WEBP, FakeMarkFiles
from tests.support.runner_fakes import FakeHarness, FakeHub, FakeProbe, FakeProvider, make_context, make_store, serving
from tests.support.scaffolding import HubHarness, build_hub
from winter_fleet.foundation.marks import Icon, icon_of
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import HostRecord, HostReport
from winter_fleet.runner.hub.internal.http_hub import HttpHostHubClient, HttpHubClient
from winter_fleet.runner.hub.mark_reports import HOST_OWNER, MarkReports
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopConfig
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.marks.model import MarkSetting

_IMAGE = MarkSetting(icon_file="a.png")


class _CountedHubClient(HttpHubClient):
    uploads = 0

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        self.uploads += 1
        super().upload_mark_icon(runner_id, icon)


class _CountedHostHubClient(HttpHostHubClient):
    uploads = 0

    def upload_mark_icon(self, icon: Icon) -> None:
        self.uploads += 1
        super().upload_mark_icon(icon)


def _assert_marks_follow_the_setting(
    files: FakeMarkFiles, report: Callable[[MarkSetting], None], uploads: Callable[[], int], mark: Callable[[], Any]
) -> None:
    png, webp = icon_of(PNG).digest, icon_of(WEBP).digest
    for _ in range(3):
        report(_IMAGE)
    assert (mark(), uploads()) == ({"emoji": None, "icon_digest": png}, 1)
    files.held["a.png"] = WEBP
    report(_IMAGE)
    assert (mark(), uploads()) == ({"emoji": None, "icon_digest": webp}, 2)
    del files.held["a.png"]
    report(_IMAGE)
    assert mark() == {"emoji": None, "icon_digest": webp}
    report(MarkSetting(emoji="🔥"))
    assert mark() == {"emoji": "🔥", "icon_digest": None}
    report(MarkSetting())
    assert (mark(), uploads()) == (None, 2)


def test_a_runners_mark_follows_its_setting_and_an_unchanged_image_uploads_once(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    client = _CountedHubClient(hub.client)
    files = FakeMarkFiles({"a.png": PNG})
    ctx = make_context(
        make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id="r1"),
        hub=FakeHub(default_runner_id="r1"),
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(
            handle=WorkerHandle(session_id="s", pid=100, process_start_time="start-100", pgid=100), verdict=None
        ),
        probe=FakeProbe(alive=set()),
        config=LoopConfig(runner_name="r1", runner_id="r1", bindings=serving(), agents=1),
        marks=MarkReports(MarkImages(files)),
    )

    def report(setting: MarkSetting) -> None:
        Registration(replace(ctx, hub=client, config=replace(ctx.config, mark=setting))).run()

    _assert_marks_follow_the_setting(
        files, report, lambda: client.uploads, lambda: hub.client.get("/api/runners").json()["runners"][0]["mark"]
    )


def test_a_hosts_mark_follows_its_setting_and_an_unchanged_image_uploads_once(tmp_path: Path) -> None:
    hub: HubHarness = build_hub(tmp_path)
    host = hub.client.post("/api/hosts", json={"name": "box"}).json()
    client = _CountedHostHubClient(hub.client, token=host["token"])
    files = FakeMarkFiles({"a.png": PNG})
    marks = MarkReports(MarkImages(files))

    def report(setting: MarkSetting) -> None:
        declared = marks.declared(HOST_OWNER, setting)
        answer = client.report(HostReport(mark=declared))
        assert isinstance(answer, HostRecord)
        marks.host_answered(declared, wanted=answer.mark_icon_wanted, hub=client)

    _assert_marks_follow_the_setting(
        files, report, lambda: client.uploads, lambda: hub.client.get(f"/api/hosts/{host['host_id']}").json()["mark"]
    )
