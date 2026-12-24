"""The mark a report declares, and the icon sent when the hub's answer asks for it.

Neither stops anything: an image that cannot be used leaves the mark out of the report, and an upload that fails is
asked for again by the next report's answer."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Final

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.marks import Icon
from winter_fleet.runner.hub.client import HubClientError, IHostReporter, IMarkIconUploader
from winter_fleet.runner.marks.images import MarkImages, MarkImageUnusable
from winter_fleet.runner.marks.model import DeclaredMark, MarkSetting

_log = get_logger("winter_fleet.runner.marks")

#: The host as an owner of a mark, beside each runner's id.
HOST_OWNER: Final = "host"


class MarkReports:
    """Each owner's — the host's, or one runner's — mark as its reports carry it. The image is read at every report, so
    a replaced file reaches the hub with no settings write. A problem is logged when it changes, not at each report."""

    def __init__(self, images: MarkImages) -> None:
        self._images = images
        self._logged: dict[str, str] = {}

    def declared(self, owner: str, setting: MarkSetting) -> DeclaredMark | None:
        """What ``setting`` declares; ``None``, which keeps the mark the hub holds, for an image that cannot be
        used."""
        if setting.icon_file is None:
            self._logged.pop(owner, None)
            return DeclaredMark(emoji=setting.emoji)
        try:
            icon = self._images.icon(setting.icon_file)
        except MarkImageUnusable as exc:
            self._warn(owner, f"the image cannot be used: {exc}")
            return None
        return DeclaredMark(icon=icon)

    def runner_answered(
        self, runner_id: str, declared: DeclaredMark | None, *, wanted: str | None, hub: IMarkIconUploader
    ) -> None:
        """Send the icon ``runner_id`` declared when the hub's reply ``wanted`` it by its digest."""
        self._answered(runner_id, declared, wanted, partial(hub.upload_mark_icon, runner_id))

    def host_answered(self, declared: DeclaredMark | None, *, wanted: str | None, hub: IHostReporter) -> None:
        """Send the icon the host declared when the hub's answer ``wanted`` it by its digest."""
        self._answered(HOST_OWNER, declared, wanted, hub.upload_mark_icon)

    def _answered(
        self, owner: str, declared: DeclaredMark | None, wanted: str | None, upload: Callable[[Icon], None]
    ) -> None:
        icon = declared.icon if declared is not None else None
        if icon is None:
            return
        if wanted == icon.digest:
            try:
                upload(icon)
            except HubClientError as exc:
                self._warn(owner, f"the image was not uploaded: {exc}")
                return
        self._logged.pop(owner, None)

    def _warn(self, owner: str, detail: str) -> None:
        if self._logged.get(owner) != detail:
            self._logged[owner] = detail
            _log.warning("mark not reported", owner=owner, detail=detail)
