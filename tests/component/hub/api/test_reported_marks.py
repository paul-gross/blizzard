"""A host's and a runner's own mark at the hub (component tier): reported, kept, cleared, and its icon uploaded."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.support.marks import PNG, WEBP
from tests.support.scaffolding import HubHarness, build_hub, emitted_events, seed_runner
from winter_fleet.foundation.marks import icon_of
from winter_fleet.hub.domain.runners.marks import MarkIconUploads

_DIGEST = icon_of(PNG).digest


def _upload(data: bytes, media_type: str = "image/png") -> dict[str, str]:
    return {"media_type": media_type, "data": base64.b64encode(data).decode()}


@dataclass(frozen=True)
class _Reporter:
    """A host or a runner as its daemon reports it, and as an operator reads it."""

    hub: HubHarness
    route: str
    icon_route: str
    body: dict[str, Any]
    headers: dict[str, str]
    view: Callable[[], dict[str, Any]]
    event: str
    retire_route: str

    def report(self, **mark: Any) -> dict[str, Any]:
        """The hub's reply to a report stating ``mark``, or leaving the member out."""
        # As ASCII JSON, so a lone surrogate reaches the hub.
        reply = self.hub.client.post(
            self.route,
            content=json.dumps({**self.body, **mark}),
            headers={"Content-Type": "application/json", **self.headers},
        )
        assert reply.is_success, reply.text
        return reply.json()

    def upload(self, body: dict[str, str]) -> Any:
        return self.hub.client.put(self.icon_route, json=body, headers=self.headers)

    def mark(self) -> dict[str, Any] | None:
        return self.view()["mark"]

    def frames(self) -> int:
        return sum(event["event"] == self.event for event in emitted_events(self.hub))


@pytest.fixture(params=["host", "runner"])
def reporter(request: pytest.FixtureRequest, tmp_path: Path) -> _Reporter:
    hub = build_hub(tmp_path)
    if request.param == "host":
        host = hub.client.post("/api/hosts", json={"name": "box"}).json()
        return _Reporter(
            hub,
            "/api/fleet/host",
            "/api/fleet/host/mark/icon",
            {"name": "box"},
            {"Authorization": f"Bearer {host['token']}"},
            lambda: hub.client.get(f"/api/hosts/{host['host_id']}").json(),
            "host-changed",
            f"/api/hosts/{host['host_id']}/retire",
        )
    return _Reporter(
        hub,
        "/api/fleet/runners",
        "/api/fleet/runners/runner-a/mark/icon",
        {"runner_id": "runner-a", "workspace_id": "ws-a"},
        {"Authorization": f"Bearer {seed_runner(hub, 'runner-a')}"},
        lambda: hub.client.get("/api/runners").json()["runners"][0],
        "runner-changed",
        "/api/runners/runner-a/retire",
    )


def test_a_reported_emoji_is_held_until_a_report_states_none(reporter: _Reporter) -> None:
    reporter.report()
    assert reporter.mark() is None

    assert reporter.report(mark={"emoji": "🔥", "icon_digest": None})["mark_icon_wanted"] is None
    assert reporter.mark() == {"emoji": "🔥", "icon_digest": None}
    reporter.report()
    assert reporter.mark() == {"emoji": "🔥", "icon_digest": None}
    reporter.report(mark={"emoji": None, "icon_digest": None})
    assert reporter.mark() is None


def test_a_changed_mark_publishes_one_frame_and_a_restated_one_none(reporter: _Reporter) -> None:
    reporter.report()
    before = reporter.frames()
    for _ in range(2):
        reporter.report(mark={"emoji": "🔥"})
    assert reporter.frames() == before + 1


@pytest.mark.parametrize(
    "junk",
    [
        None,
        {},
        [],
        7,
        "🔥",
        {"emoji": 3},
        {"emoji": None},
        {"emoji": "ok"},
        {"emoji": "\ud83d"},
        {"icon_digest": "nope"},
        {"emoji": "🚀", "icon_digest": _DIGEST},
    ],
)
def test_an_unusable_mark_is_answered_as_any_report_and_keeps_the_one_held(reporter: _Reporter, junk: Any) -> None:
    reporter.report(mark={"emoji": "🔥"})
    assert reporter.report(mark=junk)["mark_icon_wanted"] is None
    assert reporter.mark() == {"emoji": "🔥", "icon_digest": None}


def test_an_icon_not_held_is_asked_for_and_its_upload_becomes_the_mark(reporter: _Reporter) -> None:
    reporter.report(mark={"emoji": "🔥"})
    assert reporter.report(mark={"icon_digest": _DIGEST})["mark_icon_wanted"] == _DIGEST
    assert reporter.mark() == {"emoji": "🔥", "icon_digest": None}

    before = reporter.frames()
    for _ in range(2):
        assert reporter.upload(_upload(PNG)).status_code == 204
    assert reporter.mark() == {"emoji": None, "icon_digest": _DIGEST}
    assert reporter.frames() == before + 1
    assert reporter.hub.client.get(f"/api/marks/icons/{_DIGEST}").content == PNG

    assert reporter.report(mark={"icon_digest": _DIGEST})["mark_icon_wanted"] is None
    reporter.report(mark={"emoji": "🔥"})
    assert reporter.report(mark={"icon_digest": _DIGEST})["mark_icon_wanted"] is None
    assert reporter.mark() == {"emoji": None, "icon_digest": _DIGEST}


@pytest.mark.parametrize(
    "body", [_upload(b"<svg/>"), _upload(WEBP), _upload(PNG.ljust(32_769, b"\0")), {"media_type": "image/png"}]
)
def test_an_upload_that_is_no_icon_is_refused_and_holds_nothing(reporter: _Reporter, body: dict[str, str]) -> None:
    reporter.report(mark={"emoji": "🔥"})
    assert reporter.upload(body).status_code == 422
    assert reporter.mark() == {"emoji": "🔥", "icon_digest": None}


def test_an_upload_overtaken_by_a_retirement_is_refused_403_and_publishes_nothing(
    reporter: _Reporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retirement lands after the credential gate admits the call, so the upload itself refuses it."""
    reporter.report(mark={"emoji": "🔥"})
    name = "for_host" if reporter.event == "host-changed" else "for_runner"
    upload = getattr(MarkIconUploads, name)
    frames: list[int] = []

    def retire_first(*args: Any) -> bool:
        assert reporter.hub.client.post(reporter.retire_route, json={}).is_success
        frames.append(reporter.frames())
        return upload(*args)

    monkeypatch.setattr(MarkIconUploads, name, retire_first)

    refused = reporter.upload(_upload(PNG))

    assert (refused.status_code, "mark icon upload refused" in refused.json()["detail"]) == (403, True), refused.text
    assert frames == [reporter.frames()]
    assert reporter.hub.client.get(f"/api/marks/icons/{_DIGEST}").status_code == 404


def test_a_runner_uploads_no_other_runners_icon(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    seed_runner(hub, "runner-a")
    token = seed_runner(hub, "runner-b")
    refused = hub.client.put(
        "/api/fleet/runners/runner-a/mark/icon", json=_upload(PNG), headers={"Authorization": f"Bearer {token}"}
    )
    assert refused.status_code == 403
    assert [runner["mark"] for runner in hub.client.get("/api/runners").json()["runners"]] == [None, None]
