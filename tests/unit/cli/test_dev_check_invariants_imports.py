"""``blizzard dev check-invariants`` loads only its selected mode's providers, each case in a fresh interpreter."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.config_inputs import init_host, init_hub
from tests.support.loaded_modules import loaded_after_running, within

_OFFLINE_HALVES = (
    "blizzard.hub.cli.invariants",
    "blizzard.hub.cli.local_root",
    "blizzard.runner.cli.invariants",
    "blizzard.runner.cli.local_root",
)
_OFFLINE_STACK = (
    *_OFFLINE_HALVES,
    "blizzard.hub.composition",
    "blizzard.hub.config",
    "blizzard.hub.store",
    "blizzard.runner.host_root",
    "blizzard.runner.store",
    "blizzard.tools.invariants",
    "sqlalchemy",
)
_NOWHERE = "http://127.0.0.1:1"


@pytest.mark.parametrize(
    "argv",
    [
        ["dev", "check-invariants", "--hub-url", _NOWHERE],
        ["dev", "check-invariants", "--runner-url", _NOWHERE],
        ["dev", "check-invariants", "--dir", "/nonexistent"],
        ["dev", "--help"],
        ["hub", "status", "--hub-url", _NOWHERE],
    ],
    ids=["hub-url", "runner-url", "dir", "dev-help", "operator-verb"],
)
def test_a_command_that_opens_no_store_loads_no_offline_provider(argv: list[str]) -> None:
    assert within(loaded_after_running(argv), _OFFLINE_STACK) == []


def test_a_host_asked_alone_loads_no_hub_client_area() -> None:
    loaded = loaded_after_running(["dev", "check-invariants", "--runner-url", _NOWHERE])

    assert within(loaded, ("blizzard.hub.cli.wiring",)) == []
    assert "blizzard.runner.cli.daemon_wiring" in loaded


def test_a_runner_directory_alone_loads_no_hub_store(tmp_path: Path) -> None:
    init_host(tmp_path / "host")

    loaded = loaded_after_running(["dev", "check-invariants", "--runner-dir", str(tmp_path / "host")])

    assert "blizzard.runner.cli.local_root" in loaded
    assert "blizzard.runner.store.internal.invariants" in loaded
    assert (
        within(
            loaded,
            (
                "blizzard.hub.cli.invariants",
                "blizzard.hub.composition",
                "blizzard.hub.store",
                "blizzard.runner.composition",
                "blizzard.runner.host_root",
            ),
        )
        == []
    )


def test_a_hub_directory_alone_loads_no_runner_store(tmp_path: Path) -> None:
    init_hub(tmp_path / "hub")

    loaded = loaded_after_running(["dev", "check-invariants", "--hub-dir", str(tmp_path / "hub")])

    assert "blizzard.hub.store.internal.invariants" in loaded
    assert (
        within(
            loaded,
            (
                "blizzard.hub.process_root",
                "blizzard.runner.cli.invariants",
                "blizzard.runner.host_root",
                "blizzard.runner.store",
            ),
        )
        == []
    )
