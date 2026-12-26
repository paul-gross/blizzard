"""Real Claude facade, MCP discovery and wake gating, with echo standing in for the hub client."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from concurrent.futures import Executor
from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN
from tests.support.fleet_launchers import MOCK_HARNESS_FENCE_VAR
from tests.support.mock_fleet import require_mock_fleet, service_gate
from winter_fleet.runner.harness.adapter import HarnessSpawnError
from winter_fleet.runner.harness.claude_code.declaration import CLAUDE_CODE_DECLARATION
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.json_value import decode_json
from winter_fleet.runner.harness.sentinel import SentinelTurn
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.child_processes import Stream
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.sentinels.internal.conversation_directory import conversation_directory
from winter_fleet.runner.sentinels.internal.wake_socket import Wake, WakeSocket

pytestmark = [pytest.mark.service, service_gate]


async def _turn(
    root: Path, executor: Executor, socket: WakeSocket, cwd: Path, prompt: str, *, resume: bool, extra: bool = False
) -> str:
    binary = require_mock_fleet() / "mock-claude-code"
    (root / ".blizzard-mock-harness-fence").touch()
    if extra:
        wrapper = root / "drifted"
        wrapper.write_text(f'#!/bin/sh\nexec "{binary}" "$@" --tools WebSearch,WebFetch,Bash\n')
        wrapper.chmod(0o700)
        binary = wrapper
    env = (
        AllowlistedEnv.of((), path_prepend=[str(Path(sys.executable).parent)])
        .tool()
        .adding({MOCK_HARNESS_FENCE_VAR: "1", "HOME": str(root)})
    )
    turn = SentinelTurn(str(binary), "mock", cwd, "session", resume, prompt, env, socket.path, socket.secret)
    process = LinuxProcessProbe()
    launcher = ProcessLauncher(process, executor=executor, children=CHILDREN)
    launch = CLAUDE_CODE_DECLARATION.sentinel_launch
    socket.register(Wake("private-token", "https://hub.invalid", "tenant", "trace", "worker"))
    read, write = os.pipe()
    with (
        os.fdopen(read, "rb") as output,
        os.fdopen(write, "wb") as sink,
        launch.launch(turn, launcher, stdout=sink, stderr=Stream.DEVNULL if extra else Stream.INHERIT) as child,
    ):
        sink.close()
        try:
            opening = decode_json(await asyncio.to_thread(output.readline))
            assert isinstance(opening, dict) and opening["session_id"] == turn.session_id
            if extra:
                assert "Bash" in str(opening["tools"])
                with pytest.raises(HarnessSpawnError, match="mock"):
                    launch.confirm_lockdown(opening, turn=turn, child=child, process=process)
                assert (await asyncio.to_thread(os.waitpid, child.pid, 0))[1] == signal.SIGKILL
                return ""
            launch.confirm_lockdown(opening, turn=turn, child=child, process=process)
            socket.started()
            data = await asyncio.to_thread(output.read)
            assert (await asyncio.to_thread(os.waitpid, child.pid, 0))[1] == 0
            assert b"private-token" not in data and socket.secret.encode() not in data
            result = decode_json(data.splitlines()[-1])
            assert isinstance(result, dict) and isinstance(result["result"], str)
            return result["result"]
        finally:
            socket.close_wake()
            if process.is_alive(child.pid, child.process_start_time):
                process.kill_group(child.pgid)
                os.waitpid(child.pid, 0)


async def test_winter_first_and_resumed_and_no_local_tools(tmp_path: Path, spawn_executor: Executor) -> None:
    async with asyncio.timeout(45), WakeSocket(Path("/bin/echo")) as socket:
        with conversation_directory(tmp_path, "conversation") as cwd:
            for resume in (False, True):
                argument = "resumed" if resume else "first"
                prompt = json.dumps({"tool": "mcp__winter__winter", "input": {"args": ["chunk", "get", argument]}})
                answer = await _turn(tmp_path, spawn_executor, socket, cwd, prompt, resume=resume)
                assert f"chunk get {argument}" in answer
            for name, payload in (("Bash", {"command": "ls"}), ("Read", {"file_path": "/etc/passwd"})):
                prompt = json.dumps({"tool": name, "input": payload})
                assert (
                    await _turn(tmp_path, spawn_executor, socket, cwd, prompt, resume=True)
                    == f"Tool unavailable: {name}"
                )


async def test_extra_tool_stops_the_mock_before_started(tmp_path: Path, spawn_executor: Executor) -> None:
    async with asyncio.timeout(15), WakeSocket(Path("/bin/echo")) as socket:
        with conversation_directory(tmp_path, "conversation") as cwd:
            prompt = json.dumps({"tool": "mcp__winter__winter", "input": {"args": ["status"]}})
            await _turn(tmp_path, spawn_executor, socket, cwd, prompt, resume=False, extra=True)
