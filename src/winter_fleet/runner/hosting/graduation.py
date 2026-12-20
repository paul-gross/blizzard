"""Whether a directory is a host, as its files say."""

from __future__ import annotations

from enum import StrEnum


class Graduation(StrEnum):
    """Whether a directory is a host: it holds ``blizzard-host.toml`` (``GRADUATED``), holds only the
    pre-host ``blizzard-runner.toml`` (``UNGRADUATED``), or holds neither (``UNINITIALISED``)."""

    GRADUATED = "graduated"
    UNGRADUATED = "ungraduated"
    UNINITIALISED = "uninitialised"
