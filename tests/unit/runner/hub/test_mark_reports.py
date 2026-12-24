"""The mark a report declares and the icon sent when the hub asks for it (unit tier)."""

from __future__ import annotations

from dataclasses import dataclass, field

from structlog.testing import capture_logs

from tests.support.marks import PNG, WEBP, FakeMarkFiles
from winter_fleet.foundation.marks import Icon, icon_of
from winter_fleet.runner.hub.client import HubClientError
from winter_fleet.runner.hub.mark_reports import MarkReports
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.marks.model import DeclaredMark, MarkSetting

_IMAGE = MarkSetting(icon_file="a.png")


@dataclass
class _Hub:
    refuses: bool = False
    sent: list[tuple[str, Icon]] = field(default_factory=list[tuple[str, Icon]])

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        if self.refuses:
            raise HubClientError("refused")
        self.sent.append((runner_id, icon))


def test_a_report_declares_the_emoji_the_image_as_it_stands_or_no_mark() -> None:
    files = FakeMarkFiles({"a.png": PNG})
    reports = MarkReports(MarkImages(files))

    assert reports.declared("rn_a", MarkSetting(emoji="🔥")) == DeclaredMark(emoji="🔥")
    assert reports.declared("rn_a", MarkSetting()) == DeclaredMark()
    assert reports.declared("rn_a", _IMAGE) == DeclaredMark(icon=icon_of(PNG))
    files.held["a.png"] = WEBP
    assert reports.declared("rn_a", _IMAGE) == DeclaredMark(icon=icon_of(WEBP))


def test_an_unusable_image_is_left_out_and_logged_once_per_owner_until_it_changes() -> None:
    files = FakeMarkFiles()
    reports = MarkReports(MarkImages(files))

    with capture_logs() as logs:
        for owner in ("rn_a", "rn_a", "host"):
            assert reports.declared(owner, _IMAGE) is None
        files.held["a.png"] = b"<svg/>"
        assert reports.declared("rn_a", _IMAGE) is None
        files.held["a.png"] = PNG
        reports.runner_answered("rn_a", reports.declared("rn_a", _IMAGE), wanted=None, hub=_Hub())
        del files.held["a.png"]
        assert reports.declared("rn_a", _IMAGE) is None

    assert [log["owner"] for log in logs] == ["rn_a", "host", "rn_a", "rn_a"]


def test_the_icon_is_sent_only_when_its_own_digest_is_asked_for() -> None:
    reports = MarkReports(MarkImages(FakeMarkFiles({"a.png": PNG})))
    declared = reports.declared("rn_a", _IMAGE)
    hub = _Hub()

    for wanted in (None, "0" * 64):
        reports.runner_answered("rn_a", declared, wanted=wanted, hub=hub)
    reports.runner_answered("rn_a", DeclaredMark(emoji="🔥"), wanted=icon_of(PNG).digest, hub=hub)
    assert hub.sent == []

    reports.runner_answered("rn_a", declared, wanted=icon_of(PNG).digest, hub=hub)
    assert hub.sent == [("rn_a", icon_of(PNG))]


def test_a_failed_upload_is_logged_and_raises_nothing() -> None:
    reports = MarkReports(MarkImages(FakeMarkFiles({"a.png": PNG})))
    with capture_logs() as logs:
        for _ in range(2):
            declared = reports.declared("rn_a", _IMAGE)
            reports.runner_answered("rn_a", declared, wanted=icon_of(PNG).digest, hub=_Hub(refuses=True))
    assert [log["owner"] for log in logs] == ["rn_a"]
