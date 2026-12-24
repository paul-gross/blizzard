"""A mark as it is set on the host, and as a report declares it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.roles import adapter_model, domain_model


@domain_model
@dataclass(frozen=True)
class MarkSetting:
    """What ``mark.emoji`` and ``mark.icon_file`` set, at most one of them."""

    emoji: str | None = None
    icon_file: str | None = None


@domain_model
@dataclass(frozen=True)
class DeclaredMark:
    """The mark a report declares, at most one member set; neither declares none. A report carries the icon's digest
    alone: its bytes are here for when the hub asks for them."""

    emoji: str | None = None
    icon: Icon | None = None


@adapter_model
@dataclass(frozen=True)
class MarkFilesRoot:
    """The host's directory, which a relative image path is taken from."""

    path: Path
