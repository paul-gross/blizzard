"""``[auth]``'s sign-in session lengths, parsed and validated (unit tier)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.hub.config import AuthConfig, ConfigError
from winter_fleet.hub.config_keys import HUB_REGISTRY


def _auth(table: dict[str, object]) -> AuthConfig:
    return AuthConfig.of(ConfigView.root(HUB_REGISTRY, {"auth": table}, strict=True).table("auth"))


def test_session_lengths_default_to_a_day_idle_and_thirty_days_at_most() -> None:
    auth = _auth({})
    assert (auth.session_idle_seconds, auth.session_max_age_seconds) == (86400, 2592000)


def test_session_lengths_read_the_table() -> None:
    auth = _auth({"session_idle_seconds": 600, "session_max_age_seconds": 7200})
    assert (auth.session_idle, auth.session_max_age) == (timedelta(minutes=10), timedelta(hours=2))


@pytest.mark.parametrize("key", ["session_idle_seconds", "session_max_age_seconds"])
@pytest.mark.parametrize("value", [0, -1, True, 10**20])
def test_an_invalid_session_length_is_refused_naming_the_key(key: str, value: object) -> None:
    with pytest.raises(ConfigError, match=f"auth.{key}"):
        _auth({key: value})
