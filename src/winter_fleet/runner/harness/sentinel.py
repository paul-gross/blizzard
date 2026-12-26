"""A binding opts into sentinel work with both a restricted launch and a tool report reader."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.adapter import HarnessSpawnError
from winter_fleet.runner.harness.json_value import JsonObject, JsonValue
from winter_fleet.runner.harness.process_launch import IProcessLauncher, LaunchedProcess
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import StreamTarget
from winter_fleet.runner.process.owned_process import IOwnedProcessControl, kill_owned_process


@domain_model
@dataclass(frozen=True)
class SentinelTurn:
    """Inputs to one launch, deliberately independent of the worker's settings and bundle."""

    binary: str
    version: str
    cwd: Path
    session_id: str
    resume: bool
    prompt: str = field(repr=False)
    env: ChildEnv = field(repr=False)
    socket: Path
    secret: str = field(repr=False)


@domain_model
@dataclass(frozen=True)
class SentinelLaunch:
    """The binding owns the server config for the lifetime of the turn."""

    command: Callable[[SentinelTurn], AbstractContextManager[list[str]]]
    reported_tools: Callable[[JsonObject], tuple[str, ...]]
    tools: tuple[str, str, str]

    @contextmanager
    def launch(
        self, turn: SentinelTurn, launcher: IProcessLauncher, *, stdout: StreamTarget, stderr: StreamTarget
    ) -> Generator[LaunchedProcess]:
        with self.command(turn) as argv:
            child = launcher.launch(
                argv, cwd=str(turn.cwd), env=turn.env, stdin=turn.prompt, stdout=stdout, stderr=stderr
            )
            yield child

    def confirm_lockdown(
        self, opening: JsonValue, *, turn: SentinelTurn, child: LaunchedProcess, process: IOwnedProcessControl
    ) -> None:
        """Gate start on an exact report, including multiplicity. Never quote untrusted event text."""
        if isinstance(opening, dict) and sorted(self.reported_tools(opening)) == sorted(self.tools):
            return
        kill_owned_process(process, pid=child.pid, process_start_time=child.process_start_time, pgid=child.pgid)
        raise HarnessSpawnError(f"{turn.version}: this harness cannot be held to a sentinel's tools")
