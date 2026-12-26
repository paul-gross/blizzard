"""A sentinel has no worker posture and must prove the exact tool inventory."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from tests.support.selftest_probes import RecordingProcessProbe
from winter_fleet.runner.harness.adapter import HarnessSpawnError
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.claude_code.declaration import CLAUDE_CODE_DECLARATION
from winter_fleet.runner.harness.json_value import JsonObject, JsonValue
from winter_fleet.runner.harness.process_launch import LaunchedProcess
from winter_fleet.runner.harness.sentinel import SentinelTurn
from winter_fleet.runner.harness.wiring import (
    HarnessSections,
    HarnessSettings,
    declared,
    first_bindings,
    harness_catalog,
)
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv
from winter_fleet.runner.process.child_processes import Stream, StreamTarget


class _Launcher:
    def launch(
        self,
        argv: list[str],
        *,
        cwd: str | None,
        env: ChildEnv,
        stdout: StreamTarget,
        stderr: StreamTarget,
        defer_disarm: bool = False,
        stdin: str | None = None,
    ) -> LaunchedProcess:
        self.argv = argv
        self.stdin = stdin
        self.env = env
        return LaunchedProcess(1, 1, "start", lambda: None)


class _Live(RecordingProcessProbe):
    def group_alive(self, pgid: int) -> bool:
        return True

    def kill_group(self, pgid: int) -> None:
        self.killed.append(pgid)


def _turn(root: Path, resume: bool = False) -> SentinelTurn:
    return SentinelTurn(
        "claude",
        "2.1.test",
        root / "cwd",
        "session",
        resume,
        "private notes",
        AllowlistedEnv.of(()).tool(),
        root / "wake",
        "server-only",
    )


def test_only_claude_can_be_given_a_sentinel() -> None:
    assert [d for d in harness_catalog() if d.sentinel_launch is not None] == [CLAUDE_CODE_DECLARATION]
    for declaration in harness_catalog():
        if declaration != CLAUDE_CODE_DECLARATION:
            assert declaration.sign_in_env == ("XDG_DATA_HOME",)
    assert set(CLAUDE_CODE_DECLARATION.sign_in_env) == {
        "CLAUDE_CONFIG_DIR",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
    }


@pytest.mark.parametrize("autonomy", list(Autonomy))
@pytest.mark.parametrize("resume", [False, True])
def test_only_restricted_flags_and_private_server_config(tmp_path: Path, autonomy: Autonomy, resume: bool) -> None:
    settings = HarnessSettings(
        tmp_path, autonomy, tmp_path / "bundle", AllowlistedEnv.of(()), "", HarnessSections.defaults()
    )
    (launch,) = [d.sentinel_launch for d, _ in declared(settings.sections, first_bindings()) if d.sentinel_launch]
    turn = _turn(tmp_path, resume)
    turn.cwd.mkdir()
    launcher = _Launcher()
    with launch.launch(turn, launcher, stdout=Stream.DEVNULL, stderr=Stream.DEVNULL):
        assert launcher.stdin == turn.prompt
        assert launcher.env == turn.env
        config = Path(launcher.argv[launcher.argv.index("--mcp-config") + 1])
        assert config.parent == tmp_path
        assert not list(turn.cwd.iterdir())
        assert stat.S_IMODE(config.stat().st_mode) == 0o600
        assert json.loads(config.read_text())["mcpServers"]["winter"]["env"] == {
            "WR_SENTINEL_SOCKET": str(turn.socket),
            "WR_SENTINEL_SECRET": turn.secret,
        }
        assert launcher.argv == [
            "claude",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--resume" if resume else "--session-id",
            "session",
            "--tools",
            "WebSearch,WebFetch",
            "--strict-mcp-config",
            "--mcp-config",
            str(config),
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            "WebSearch",
            "WebFetch",
            "mcp__winter__winter",
        ]
    assert not config.exists()


@pytest.mark.parametrize(
    "tools",
    [
        None,
        [],
        ["WebSearch", "WebFetch"],
        ["WebSearch", "WebFetch", "mcp__winter__winter", "Read"],
        ["WebSearch", "WebSearch", "WebFetch"],
        ["WebSearch", "WebFetch", {}],
    ],
)
def test_failed_lockdown_kills_the_group_and_names_version(tmp_path: Path, tools: list[JsonValue] | None) -> None:
    process = _Live()
    opening: JsonObject | None = {"type": "system", "subtype": "init", "tools": tools} if tools is not None else None
    with pytest.raises(HarnessSpawnError, match=r"2\.1\.test: this harness cannot be held"):
        CLAUDE_CODE_DECLARATION.sentinel_launch.confirm_lockdown(
            opening, turn=_turn(tmp_path), child=LaunchedProcess(42, 43, "start", lambda: None), process=process
        )
    assert process.killed == [43]
