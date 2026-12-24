"""The ``[mark]`` tables of the host file (unit tier): the host's own and each runner's, parsed and written back."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.config_inputs import load_host_config
from winter_fleet.runner.host_config import HostConfig, HostConfigError
from winter_fleet.runner.marks.model import MarkSetting

_RUNNER = """
[[workspace]]
id = "ws"
root = "/w"

[[runner]]
name = "r"
agents = 1
projects = [{ project = "p", workspace = "ws" }]
"""


def _load(root: Path, text: str) -> HostConfig:
    root.mkdir(exist_ok=True)
    (root / "winter-host.toml").write_text(text)
    return load_host_config(root)


def _runner_mark(config: HostConfig) -> MarkSetting:
    own = config.runners[0].own
    assert own is not None, config.runners[0]
    return MarkSetting(own.mark_emoji, own.mark_icon_file)


@pytest.mark.parametrize(
    ("host", "runner", "expected"),
    [
        (
            '[mark]\nemoji = "#️⃣"\n',
            '[runner.mark]\nicon_file = "r.png"\n',
            (MarkSetting("#️⃣"), MarkSetting(None, "r.png")),
        ),
        ('[mark]\nicon_file = "h.png"\n', "", (MarkSetting(None, "h.png"), MarkSetting())),
        ("", '[runner.mark]\nemoji = "🔥"\n', (MarkSetting(), MarkSetting("🔥"))),
    ],
)
def test_the_hosts_mark_and_a_runners_are_each_its_own_and_round_trip(
    tmp_path: Path, host: str, runner: str, expected: tuple[MarkSetting, MarkSetting]
) -> None:
    config = _load(tmp_path / "a", f"{host}{_RUNNER}{runner}")
    again = _load(tmp_path / "b", config.to_toml())
    for read in (config, again):
        assert (read.mark, _runner_mark(read)) == expected


@pytest.mark.parametrize(
    ("body", "named"),
    [
        ('emoji = "🔥"\nicon_file = "a.png"', ["mark.emoji", "mark.icon_file"]),
        ('emoji = "ok"', ["mark.emoji"]),
        ("emoji = 3", ["mark.emoji"]),
        ('icon_file = " "', ["mark.icon_file"]),
        ("icon_file = 3", ["mark.icon_file"]),
    ],
)
def test_a_mark_breaking_the_rules_is_refused_naming_its_keys(tmp_path: Path, body: str, named: list[str]) -> None:
    with pytest.raises(HostConfigError) as refused:
        _load(tmp_path / "host", f"[mark]\n{body}\n{_RUNNER}")
    assert all(name in str(refused.value) for name in named)

    halted = _load(tmp_path / "runner", f"{_RUNNER}[runner.mark]\n{body}\n").runners[0]
    assert halted.own is None
    assert all(name in str(halted) for name in named)


def test_a_missing_image_file_refuses_no_host_file(tmp_path: Path) -> None:
    config = _load(tmp_path / "host", '[mark]\nicon_file = "gone.png"\n' + _RUNNER)
    assert config.mark == MarkSetting(None, "gone.png")
