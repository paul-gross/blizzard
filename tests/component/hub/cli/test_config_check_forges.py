"""``winter-fleet hub config check-forges`` against a migrated store on disk (component tier)."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner, Result

from tests.support.config_inputs import init_hub
from winter_fleet.cli.main import blizzard


def _check(directory: Path) -> Result:
    return CliRunner().invoke(blizzard, ["hub", "config", "check-forges", "--dir", str(directory)])


def test_a_store_with_a_forges_table_has_nothing_left_to_carry(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")

    result = _check(config.root)

    assert result.exit_code == 0, result.output
    assert "nothing left to carry" in result.output


def test_a_directory_with_no_store_is_refused_and_creates_none(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    store = config.data_dir.parent
    for path in list(store.rglob("*.db*")):
        path.unlink()

    result = _check(config.root)

    assert result.exit_code == 1
    assert "nothing to check" in result.output
    assert not list(store.rglob("*.db*"))
