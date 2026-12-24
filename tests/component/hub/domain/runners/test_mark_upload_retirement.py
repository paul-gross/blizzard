"""An icon upload is refused for a retired host or runner, and lands only on the lifecycle it was decided on (component
tier)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.marks import PNG
from tests.support.scaffolding import build_hub, seed_runner
from winter_fleet.foundation.marks import Mark, icon_of
from winter_fleet.hub.domain.kernel.mark_icons import IReadMarkIcons
from winter_fleet.hub.domain.runners.host import Host, HostRetired, IReadHostRegistry
from winter_fleet.hub.domain.runners.marks import MarkIconUploads
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry, RunnerRegistration, RunnerRetired

_ICON = icon_of(PNG)


@dataclass(frozen=True)
class _Uploader:
    """A host or a runner: its record as the store holds it now, and an upload decided on a record already read."""

    read: Callable[[], Host | RunnerRegistration]
    upload: Callable[[Host | RunnerRegistration], bool]
    retire: Callable[[], None]
    held: Callable[[], bool]


@pytest.fixture(params=["host", "runner"])
def uploader(request: pytest.FixtureRequest, tmp_path: Path) -> _Uploader:
    hub = build_hub(tmp_path)
    uploads = hub.default_adapter(MarkIconUploads)
    if request.param == "host":
        route = f"/api/hosts/{hub.client.post('/api/hosts', json={'name': 'box'}).json()['host_id']}"
    else:
        seed_runner(hub, "runner-a")
        route = "/api/runners/runner-a"
    owner_id = route.rsplit("/", 1)[1]

    def read() -> Host | RunnerRegistration:
        if request.param == "host":
            record = hub.default_adapter(IReadHostRegistry).get_host(owner_id)
        else:
            record = hub.default_adapter(IReadRunnerRegistry).get_runner(owner_id)
        assert record is not None
        return record

    def upload(record: Host | RunnerRegistration) -> bool:
        return uploads.for_host(record, _ICON) if isinstance(record, Host) else uploads.for_runner(record, _ICON)

    def retire() -> None:
        assert hub.client.post(f"{route}/retire", json={}).is_success

    return _Uploader(read, upload, retire, lambda: hub.default_adapter(IReadMarkIcons).holds(_ICON.digest))


def test_an_upload_decided_before_a_retirement_writes_nothing_after_it(uploader: _Uploader) -> None:
    read_before = uploader.read()
    uploader.retire()

    with pytest.raises((HostRetired, RunnerRetired)):
        uploader.upload(read_before)

    assert (uploader.read().mark, uploader.held()) == (None, False)


def test_an_upload_for_a_record_read_retired_is_refused(uploader: _Uploader) -> None:
    uploader.retire()

    with pytest.raises((HostRetired, RunnerRetired)):
        uploader.upload(uploader.read())

    assert (uploader.read().mark, uploader.held()) == (None, False)


def test_an_upload_for_an_unretired_record_becomes_its_mark(uploader: _Uploader) -> None:
    assert uploader.upload(uploader.read())
    assert (uploader.read().mark, uploader.held()) == (Mark(icon_digest=_ICON.digest), True)
