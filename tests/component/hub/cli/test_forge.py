"""``blizzard hub forge``'s rate reserve options (component tier) — a real ``build_hosted_app`` the commands' requests
are routed into."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from blizzard.hub.cli import hub as hub_group
from tests.support.config_inputs import build_hosted_hub_app, init_hub
from tests.support.worker_http import Bound, bind_stubs

_HUB = "http://hub.local:8421"


@pytest.fixture
def bound(tmp_path: Path) -> Iterator[Bound]:
    config = init_hub(tmp_path / "hub")
    with TestClient(build_hosted_hub_app(config)) as client:

        def forward(method: str, url: str, *, timeout: float, **kwargs: Any):
            return client.request(method.upper(), urlsplit(url).path, **kwargs)

        yield bind_stubs(request=forward)


def _forge(bound: Bound, *args: str):
    return bound.runner.invoke(hub_group, ["forge", *args], env={"BZ_HUB_URL": _HUB})


def _reserve(bound: Bound) -> tuple[int | None, int | None]:
    shown = json.loads(_forge(bound, "get", "ghe", "--json").stdout)
    return shown["rate_reserve_watching_pct"], shown["rate_reserve_sweeping_pct"]


def _create(bound: Bound, *args: str) -> None:
    created = _forge(bound, "create", "ghe", "--kind", "github", "--api-base", "https://ghe.example", *args)
    assert created.exit_code == 0, created.output


def test_the_options_set_both_reserves_and_each_clear_option_clears_its_own(bound: Bound) -> None:
    _create(bound, "--rate-reserve-watching", "30", "--rate-reserve-sweeping", "60")
    assert _reserve(bound) == (30, 60)
    edited = _forge(bound, "edit", "ghe", "--rate-reserve-watching", "35", "--rate-reserve-sweeping", "65")
    assert edited.exit_code == 0, edited.output
    assert _reserve(bound) == (35, 65)

    assert _forge(bound, "edit", "ghe", "--clear-rate-reserve-watching").exit_code == 0
    assert _reserve(bound) == (None, 65)
    assert _forge(bound, "edit", "ghe", "--rate-reserve-watching", "10").exit_code == 0
    assert _forge(bound, "edit", "ghe", "--clear-rate-reserve-sweeping").exit_code == 0
    assert _reserve(bound) == (10, None)


@pytest.mark.parametrize("side", ["watching", "sweeping"])
def test_setting_and_clearing_one_reserve_together_is_a_usage_error(bound: Bound, side: str) -> None:
    _create(bound)

    refused = _forge(bound, "edit", "ghe", f"--rate-reserve-{side}", "30", f"--clear-rate-reserve-{side}")

    assert refused.exit_code == 2
    assert f"choose either --rate-reserve-{side} or --clear-rate-reserve-{side}" in refused.output


def test_a_broken_pair_is_refused_naming_both_fields(bound: Bound) -> None:
    _create(bound)

    refused = _forge(bound, "edit", "ghe", "--rate-reserve-watching", "50")

    assert refused.exit_code == 1
    assert "rate_reserve_watching_pct" in refused.output and "rate_reserve_sweeping_pct" in refused.output
    assert _reserve(bound) == (None, None)
