"""``blizzard hub forge`` (component tier) — a real ``build_hosted_app`` the commands' requests are routed into."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from tests.support.config_inputs import build_hosted_hub_app, init_hub
from tests.support.worker_http import Bound, bind_stubs
from winter_fleet.hub.cli import hub as hub_group

_HUB = "http://hub.local:8421"

_bound: dict[str, Bound] = {}
"""The collaborators the ``client`` fixture bound over its in-process app, for the invoker below."""


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = init_hub(tmp_path / "hub")
    with TestClient(build_hosted_hub_app(config)) as c:

        def forward(method: str, url: str, *, timeout: float, **kwargs: Any):
            return c.request(method.upper(), urlsplit(url).path, **kwargs)

        _bound["hub"] = bind_stubs(request=forward)
        yield c


def _forge(args: list[str]):
    return _bound["hub"].runner.invoke(hub_group, ["forge", *args], env={"BZ_HUB_URL": _HUB})


def _create(*extra: str) -> None:
    created = _forge(["create", "ghe", "--kind", "github", "--api-base", "https://ghe.example/api/v3", *extra])
    assert created.exit_code == 0, created.output


def _timing(client: TestClient) -> tuple[object, object]:
    read = client.get("/api/forges/ghe").json()
    return read["attempt_timeout_seconds"], read["retry_delays_seconds"]


def _reserve() -> tuple[int | None, int | None]:
    shown = json.loads(_forge(["get", "ghe", "--json"]).stdout)
    return shown["rate_reserve_watching_pct"], shown["rate_reserve_sweeping_pct"]


def test_create_sets_both_fields_and_get_shows_them(client: TestClient) -> None:
    _create("--attempt-timeout", "12", "--retry-delays", "2,5")

    assert _timing(client) == (12.0, [2.0, 5.0])
    shown = _forge(["get", "ghe"])
    assert shown.exit_code == 0, shown.output
    assert "attempt_timeout_seconds 12  retry_delays_seconds 2,5" in shown.output


def test_get_shows_the_defaults_of_an_unset_forge(client: TestClient) -> None:
    _create()

    shown = _forge(["get", "ghe"])

    assert "attempt_timeout_seconds default (30)  retry_delays_seconds default (1,3)" in shown.output


def test_edit_sets_none_as_no_retry_and_clear_resets_each_field(client: TestClient) -> None:
    _create()

    edited = _forge(["edit", "ghe", "--attempt-timeout", "7.5", "--retry-delays", "none"])
    assert edited.exit_code == 0, edited.output
    assert _timing(client) == (7.5, [])
    assert "retry_delays_seconds none" in _forge(["get", "ghe"]).output

    cleared = _forge(["edit", "ghe", "--clear", "attempt-timeout", "--clear", "retry-delays"])
    assert cleared.exit_code == 0, cleared.output
    assert _timing(client) == (None, None)


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        (["--attempt-timeout", "5", "--clear", "attempt-timeout"], "--attempt-timeout and --clear attempt-timeout"),
        (["--retry-delays", "1", "--clear", "retry-delays"], "--retry-delays and --clear retry-delays"),
        (["--retry-delays", "1,x"], "is not 'none' or comma-separated seconds"),
        (["--retry-delays", "1,inf"], "is not 'none' or comma-separated seconds"),
        (["--attempt-timeout", "nan"], "'nan' is not a valid float."),
        (["--attempt-timeout", "1_000"], "'1_000' is not a valid float."),
    ],
)
def test_edit_refuses_a_value_beside_its_clear_and_an_unreadable_list(
    client: TestClient, args: list[str], refusal: str
) -> None:
    _create()

    refused = _forge(["edit", "ghe", *args])

    assert refused.exit_code == 2
    assert refusal in refused.output
    assert client.get("/api/forges/ghe").json()["revision"] == 1


def test_the_options_set_both_reserves_and_each_clear_option_clears_its_own(client: TestClient) -> None:
    _create("--rate-reserve-watching", "30", "--rate-reserve-sweeping", "60")
    assert _reserve() == (30, 60)
    edited = _forge(["edit", "ghe", "--rate-reserve-watching", "35", "--rate-reserve-sweeping", "65"])
    assert edited.exit_code == 0, edited.output
    assert _reserve() == (35, 65)

    assert _forge(["edit", "ghe", "--clear-rate-reserve-watching"]).exit_code == 0
    assert _reserve() == (None, 65)
    assert _forge(["edit", "ghe", "--rate-reserve-watching", "10"]).exit_code == 0
    assert _forge(["edit", "ghe", "--clear-rate-reserve-sweeping"]).exit_code == 0
    assert _reserve() == (10, None)


@pytest.mark.parametrize("side", ["watching", "sweeping"])
def test_setting_and_clearing_one_reserve_together_is_a_usage_error(client: TestClient, side: str) -> None:
    _create()

    refused = _forge(["edit", "ghe", f"--rate-reserve-{side}", "30", f"--clear-rate-reserve-{side}"])

    assert refused.exit_code == 2
    assert f"choose either --rate-reserve-{side} or --clear-rate-reserve-{side}" in refused.output


def test_a_broken_pair_is_refused_naming_both_fields(client: TestClient) -> None:
    _create()

    refused = _forge(["edit", "ghe", "--rate-reserve-watching", "50"])

    assert refused.exit_code == 1
    assert "rate_reserve_watching_pct" in refused.output and "rate_reserve_sweeping_pct" in refused.output
    assert _reserve() == (None, None)
