"""An app over a host root refuses what that root supplies, and one without a host root refuses to be built with no
store engine."""

from pathlib import Path
from typing import Any, cast

import pytest

from winter_fleet.foundation.registry.scopes import Resolver
from winter_fleet.runner.app import create_app
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_layout import HostLayout


@pytest.mark.parametrize(
    "supplied",
    [
        {"hub_http_client": object()},
        {"hub_retry_clock": object()},
        {"hub_proxy_client": object()},
        {"workspaces": ()},
        {"overrides": object()},
        {"halted": (object(),)},
        {"runners": (object(),)},
        {"subscriptions": ()},
        {"flags": object()},
        {"engine": object()},
        {"clock": object()},
        {"platform_tracing": object()},
    ],
    ids=lambda supplied: next(iter(supplied)),
)
def test_an_app_over_a_host_root_refuses_what_the_root_supplies(tmp_path: Path, supplied: dict[str, Any]) -> None:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    with pytest.raises(TypeError, match="takes its runners"):
        cast("Any", create_app)(config, host_resolver=cast("Resolver", object()), **supplied)


def test_an_app_without_a_host_root_refuses_to_be_built_without_a_store_engine(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    with pytest.raises(TypeError, match="store engine"):
        cast("Any", create_app)(config, flags=object())
