"""What each hub local verb loads, in a fresh interpreter: no other group's module and no client wiring.

Each verb runs far enough to open its root: an offline verb against a runtime root whose store holds no schema,
``init`` and ``migrate`` over a store they move."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from tests.support.config_inputs import init_hub, migrate_hub
from tests.support.loaded_modules import loaded_after_running, within
from winter_fleet.hub.cli import _COMMANDS  # pyright: ignore[reportPrivateUsage]  # the sibling groups come from it
from winter_fleet.hub.secrets import ENV_SECRET_KEY

_CLIENT_WIRING = {"winter_fleet.cli.wiring", "winter_fleet.hub.cli.wiring"}

#: Each local verb's argv, and the module of its group.
_VERBS = {
    "check-forges": (["config", "check-forges"], "config"),
    "import-legacy": (["config", "import-legacy"], "config"),
    "rotate-key": (["secret", "rotate-key"], "secret"),
}


def _runtime_root(tmp_path: Path) -> Path:
    root = tmp_path / "hub"
    (root / "data").mkdir(parents=True)
    (root / "blizzard-hub.toml").write_text(f'db_url = "sqlite:///{root / "hub.db"}"\n')
    (root / "hub.db").touch()
    return root


@pytest.mark.parametrize("verb", sorted(_VERBS))
def test_a_local_verb_loads_no_sibling_group_and_no_client_wiring(verb: str, tmp_path: Path) -> None:
    argv, group = _VERBS[verb]
    key = base64.b64encode(bytes(range(32))).decode()

    loaded = loaded_after_running(["hub", *argv, "--dir", str(_runtime_root(tmp_path))], env={ENV_SECRET_KEY: key})

    own = _COMMANDS[group].partition(":")[0]
    siblings = {target.partition(":")[0] for target in _COMMANDS.values()} - {own}
    assert {own, "winter_fleet.hub.cli.local_root", "winter_fleet.hub.cli.local_wiring"} <= loaded
    assert siblings & loaded == set()
    assert _CLIENT_WIRING & loaded == set()
    daemon = within(loaded, ("winter_fleet.hub.app", "winter_fleet.hub.process_root"))
    # check-forges selects its own area alone; the others load the whole store-backed hub registry by design.
    assert daemon == ([] if verb == "check-forges" else ["winter_fleet.hub.process_root"])


@pytest.mark.parametrize("verb", ["init", "migrate"])
def test_a_store_move_loads_no_sibling_group_and_no_client_wiring(verb: str, tmp_path: Path) -> None:
    root = tmp_path / "hub"
    if verb == "migrate":
        init_hub(root)
        migrate_hub(root, down="20261101_0900_turn_page")
    argv = ["hub", "init", str(root)] if verb == "init" else ["hub", "migrate", "--dir", str(root)]

    loaded = loaded_after_running(argv)

    own = _COMMANDS[verb].partition(":")[0]
    siblings = {target.partition(":")[0] for target in _COMMANDS.values()} - {own}
    # The local root loads on every run of the verb; the process root only once a move is recorded through it.
    assert {own, "winter_fleet.hub.cli.local_root", "winter_fleet.hub.process_root"} <= loaded
    assert siblings & loaded == set()
    assert _CLIENT_WIRING & loaded == set()
