"""``winter-fleet hub config check`` against an initialized hub root on disk (component tier)."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.config_inputs import init_hub
from winter_fleet.cli.main import services
from winter_fleet.hub.config import config_path


def _check(directory: Path) -> Result:
    return CliRunner().invoke(services, ["hub", "config", "check", "--dir", str(directory)])


def _tree(root: Path) -> dict[Path, tuple[int, int]]:
    return {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def no_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("the check bound a socket")

    monkeypatch.setattr(socket.socket, "bind", refuse)


@pytest.mark.usefixtures("no_listener")
def test_a_valid_config_passes_without_writing_anything(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    before = _tree(config.root)

    result = _check(config.root)

    assert result.exit_code == 0, result.output
    assert result.output == f"{config.root}: the hub configuration is valid\n"
    assert _tree(config.root) == before


@pytest.mark.usefixtures("no_listener")
@pytest.mark.parametrize(
    ("line", "replacement", "problem"),
    [
        ("port = 8421", "port = 'not a port'", "not a port"),
        ('host = "127.0.0.1"', 'host = "127.0.0.1"\ndb_url = "sqlite:////elsewhere/hub.db"', "/elsewhere/hub.db"),
    ],
)
def test_an_invalid_config_fails_naming_the_problem_and_writes_nothing(
    tmp_path: Path, line: str, replacement: str, problem: str
) -> None:
    config = init_hub(tmp_path / "hub")
    path = config_path(config.root)
    path.write_text(path.read_text().replace(line, replacement))
    before = _tree(config.root)

    result = _check(config.root)

    assert result.exit_code == 1
    assert result.output.startswith("Error: ") and problem in result.output
    assert _tree(config.root) == before


@pytest.mark.usefixtures("no_listener")
@pytest.mark.parametrize(
    ("line", "replacement", "problem"),
    [
        ('route_token_mode = "warn"', 'route_token_mode = "bogus"', "bogus"),
        ('mode = "none"', 'mode = "nonsense"', "nonsense"),
    ],
)
def test_a_key_outside_the_bootstrap_set_is_checked_too(
    tmp_path: Path, line: str, replacement: str, problem: str
) -> None:
    config = init_hub(tmp_path / "hub")
    path = config_path(config.root)
    text = path.read_text()
    assert line in text
    path.write_text(text.replace(line, replacement))
    before = _tree(config.root)

    result = _check(config.root)

    assert result.exit_code == 1, result.output
    assert result.output.startswith("Error: ") and problem in result.output
    assert _tree(config.root) == before


def test_an_uninitialized_directory_is_refused_and_left_empty(tmp_path: Path) -> None:
    result = _check(tmp_path)

    assert result.exit_code == 1
    assert "is not an initialized hub runtime" in result.output
    assert list(tmp_path.iterdir()) == []
