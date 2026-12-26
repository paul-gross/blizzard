"""One stdio tool, with a new wake grant for each native hub command."""

import asyncio
from dataclasses import dataclass

from mcp.server import MCPServer
from mcp.server.mcpserver.tools import Tool

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.runner.process.child_env import ChildEnv
from winter_fleet.runner.process.child_processes import ChildLaunchError, IChildProcesses
from winter_fleet.runner.sentinels.internal.wake_socket import WakeGrant, request_grant

_LIMIT = 64 * 1024


@adapter_model
@dataclass(frozen=True)
class Answer:
    call_id: str
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool = False


def _run(
    children: IChildProcesses, grant: WakeGrant, secret: str, call_id: str, args: list[str], stdin: str, timeout: float
) -> Answer:
    wake = grant.wake
    env = {
        "WR_FLEET": "1",
        "WH_TOKEN": wake.token,
        "WH_URL": wake.url,
        "WH_TENANT": wake.tenant,
        "WR_LEASE_TOKEN": secret,
        "WR_WORKER_URL": wake.worker_url,
        "WR_TRACEPARENT": wake.traceparent,
        "WH_SENTINEL": "1",
        "WH_CALL_ID": call_id,
    }
    result = children.run(
        [str(grant.client), *args], cwd=None, env=ChildEnv(tuple(env.items())), input=stdin, timeout=timeout
    )
    if result.timed_out:
        raise TimeoutError
    if any(value and (value in result.stdout or value in result.stderr) for value in (wake.token, secret)):
        return Answer(call_id, 1, "", "Credential in output redacted")
    out = result.stdout.encode()
    err = result.stderr.encode()
    stdout = out[:_LIMIT].decode(errors="ignore")
    stderr = err[: max(0, _LIMIT - len(out))].decode(errors="ignore")
    assert result.exit_code is not None
    return Answer(call_id, result.exit_code, stdout, stderr, len(out) + len(err) > _LIMIT)


class ToolServer:
    def __init__(self, path: str, secret: str, clock: IClock, children: IChildProcesses, timeout: float = 120) -> None:
        self._path = path
        self._secret = secret
        self._clock = clock
        self._children = children
        self._timeout = timeout

    def serve(self) -> None:
        tool = Tool.from_function(self.winter)
        tool.parameters["additionalProperties"] = False
        MCPServer[None]("winter", tools=[tool]).run()

    async def winter(self, args: list[str], stdin: str = "") -> Answer:
        """Run one winter hub command. Pass args without winter hub, e.g. ["chunk", "get", ID] to read a
        waking chunk. Use sentinel notes set or sentinel report with stdin to save notes or send a report.
        Use sentinel conversation list --search TEXT and sentinel conversation show ID for earlier conversations."""
        call_id = Id.mint("call", self._clock).value
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timeout
            async with asyncio.timeout_at(deadline):
                grant = await request_grant(self._path, self._secret)
                if grant is None:
                    return Answer(call_id, 1, "", "No active wake")

                def run() -> Answer:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise TimeoutError
                    return _run(self._children, grant, self._secret, call_id, args, stdin, remaining)

                return await asyncio.to_thread(run)
        except TimeoutError:
            return Answer(call_id, 124, "", "Command timed out")
        except (ChildLaunchError, OSError, ValueError):
            return Answer(call_id, 1, "", "Hub command unavailable")
