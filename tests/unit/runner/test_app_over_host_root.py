"""An app over a host root refuses what that root supplies."""

from pathlib import Path
from typing import Any, cast

import pytest

from blizzard.foundation.registry.scopes import Resolver
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_layout import HostLayout
from tests.support.config_inputs import create_runner_app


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
    ],
    ids=lambda supplied: next(iter(supplied)),
)
def test_an_app_over_a_host_root_refuses_what_the_root_supplies(tmp_path: Path, supplied: dict[str, Any]) -> None:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    with pytest.raises(TypeError, match="takes its runners"):
        create_runner_app(config, host_resolver=cast("Resolver", object()), **supplied)
