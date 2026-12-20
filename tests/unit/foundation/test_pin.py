"""Installed and editable distribution version selection."""

from __future__ import annotations

import importlib
import importlib.metadata
from unittest.mock import Mock

import pytest

import winter_fleet


@pytest.mark.parametrize(
    ("direct_url", "expected"),
    [
        (None, "9.9.9rc1"),
        ('{"url":"file:///wheel.whl","archive_info":{}}', "9.9.9rc1"),
        ('{"url":"file:///src","dir_info":{"editable":false}}', "9.9.9rc1"),
        ('{"url":"file:///src","dir_info":{"editable":true}}', "0.7.0.dev0"),
    ],
)
def test_version_tracks_installation_kind(
    monkeypatch: pytest.MonkeyPatch, direct_url: str | None, expected: str
) -> None:
    dist = Mock(version="9.9.9rc1")
    dist.read_text.return_value = direct_url

    def installed_distribution(_: str) -> Mock:
        return dist

    with monkeypatch.context() as patch:
        patch.setattr(importlib.metadata, "distribution", installed_distribution)
        assert importlib.reload(winter_fleet).__version__ == expected
    importlib.reload(winter_fleet)
