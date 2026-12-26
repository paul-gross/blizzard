"""The refusal text an init prints when host registration stops."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.config_inputs import FLAG_REGISTRY, STRICT
from winter_fleet.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from winter_fleet.runner.cli.runtime import (
    _host_stopped,  # pyright: ignore[reportPrivateUsage]
    _Rerun,  # pyright: ignore[reportPrivateUsage]
)
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.hub.host_bootstrap import HostBootstrapStop, HostBootstrapStopped
from winter_fleet.runner.hub.internal.token_file import HubTokenFile

_LEGACY_HOST = """hub_url = "https://hub.example"
host_token = "tok-file"

[[workspace]]
id = "ws"
root = "/w"

[[runner]]
name = "r-one"
id = "rn_1"
agents = 1
projects = [{ project = "p", workspace = "ws" }]
"""


def test_an_overriding_file_token_on_a_legacy_only_host_names_the_legacy_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(HOST_TOKEN_VARIABLE, raising=False)
    root = tmp_path / "host"
    root.mkdir()
    legacy = root / "blizzard-host.toml"
    legacy.write_text(_LEGACY_HOST)
    config = HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT)

    message = _host_stopped(
        HostBootstrapStopped(HostBootstrapStop.HOST_TOKEN_OVERRIDDEN),
        config,
        HubTokenFile.of(root, HOST_TOKEN_VARIABLE),
        _Rerun(root=root, tenant_id=None, allow_readd=False),
    )

    assert f"host_token in {legacy.resolve()}" in message
    assert "winter-host.toml" not in message
