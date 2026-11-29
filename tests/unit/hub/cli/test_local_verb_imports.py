"""What each hub local verb loads, in a fresh interpreter: no other group's module and no client wiring.

Each verb runs far enough to open its root, against a runtime root whose store holds no schema."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from blizzard.hub.cli import _COMMANDS  # pyright: ignore[reportPrivateUsage]  # the sibling groups come from it
from blizzard.hub.secrets import ENV_SECRET_KEY
from tests.support.loaded_modules import loaded_after_running, within

_CLIENT_WIRING = {"blizzard.cli.wiring", "blizzard.hub.cli.wiring"}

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
    assert {own, "blizzard.hub.cli.local_root", "blizzard.hub.cli.local_wiring"} <= loaded
    assert siblings & loaded == set()
    assert _CLIENT_WIRING & loaded == set()
    daemon = within(loaded, ("blizzard.hub.app", "blizzard.hub.process_root"))
    # check-forges selects its own area alone; the others load the whole store-backed hub registry by design.
    assert daemon == ([] if verb == "check-forges" else ["blizzard.hub.process_root"])
