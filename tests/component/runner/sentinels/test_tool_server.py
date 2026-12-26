"""The stdio protocol, runner socket and process group against real children."""

import asyncio
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from tests.support.child_launch import CHILDREN
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.sentinels.internal.wake_socket import Wake, WakeSocket
from winter_fleet.runner.sentinels.tool_server import ToolServer

_WAKE = Wake("wake-credential", "https://hub.example", "tenant", "trace", "http://worker")


def _client(root: Path, body: str) -> Path:
    path = root / "hub"
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o700)
    return path


async def test_stdio_calls_the_pinned_client_with_exact_argv_stdin_cwd_and_environment(tmp_path: Path) -> None:
    hub = _client(
        tmp_path,
        """import json, os, sys
from pathlib import Path
assert os.environ["WH_TOKEN"] == "wake-credential"
print(json.dumps([sys.argv[1:], sys.stdin.read(), os.getcwd(), os.environ["WH_CALL_ID"],
                  sorted(pair.split("=")[0] for pair in Path("/proc/self/environ").read_text().strip("\\0").split("\\0"))]))
print("diagnostic", file=sys.stderr)
sys.exit(7)
""",
    )
    args = [";", "$(touch injected)", "'words'", 'a"b', "two\nlines"]
    async with WakeSocket(hub) as sock:
        sock.register(_WAKE)
        sock.started()
        (tmp_path / ".winterrc").write_text("untrusted")
        params = StdioServerParameters(
            command=str(Path(sys.executable).with_name("winter-fleet")),
            args=["runner", "sentinel-tool"],
            env={"WR_SENTINEL_SOCKET": str(sock.path), "WR_SENTINEL_SECRET": sock.secret},
            cwd=tmp_path,
        )
        async with Client(params) as session:
            (tool,) = (await session.list_tools()).tools
            assert tool.name == "winter"
            assert tool.input_schema["additionalProperties"] is False
            response = await session.call_tool("winter", {"args": args, "stdin": "body\n"})
            answer = response.structured_content
            assert answer is not None, response
            assert answer["exit_code"] == 7
            assert answer["stderr"] == "diagnostic\n"
            assert answer["call_id"].startswith("call_")
            assert json.loads(answer["stdout"]) == [
                args,
                "body\n",
                str(tmp_path),
                answer["call_id"],
                sorted(
                    [
                        "WR_FLEET",
                        "WH_TOKEN",
                        "WH_URL",
                        "WH_TENANT",
                        "WR_LEASE_TOKEN",
                        "WR_WORKER_URL",
                        "WR_TRACEPARENT",
                        "WH_SENTINEL",
                        "WH_CALL_ID",
                    ]
                ),
            ]
            assert not (tmp_path / "injected").exists()
            sock.close_wake()
            refused = (await session.call_tool("winter", {"args": []})).structured_content
            assert refused and refused["exit_code"] == 1 and refused["call_id"] != answer["call_id"]


async def test_waits_for_start_and_refuses_failed_start_and_wrong_secret(tmp_path: Path) -> None:
    async with WakeSocket(_client(tmp_path, "print('ok')")) as sock:
        server = ToolServer(str(sock.path), sock.secret, SystemClock(), CHILDREN)
        async with asyncio.timeout(2):
            assert (await server.winter([])).stderr == "No active wake"
        sock.register(_WAKE)
        waiting = asyncio.create_task(server.winter([]))
        assert not (await asyncio.wait([waiting], timeout=0.05))[0]
        sock.close_wake()
        sock.register(_WAKE)
        assert (await waiting).exit_code == 1
        waiting = asyncio.create_task(server.winter([]))
        assert not (await asyncio.wait([waiting], timeout=0.05))[0]
        sock.started()
        assert (await waiting).stdout == "ok\n"
        wrong = ToolServer(str(sock.path), "wrong", SystemClock(), CHILDREN)
        assert (await wrong.winter([])).exit_code == 1


async def test_credentials_are_withheld_and_output_shares_one_byte_budget(tmp_path: Path) -> None:
    hub = _client(
        tmp_path,
        """import os, sys
if len(sys.argv) > 1:
    print(os.environ["WH_TOKEN"])
    print(os.environ["WR_LEASE_TOKEN"], file=sys.stderr)
else:
    print("é" * 32000, end="")
    print("x" * 5000, file=sys.stderr)
""",
    )
    async with WakeSocket(hub) as sock:
        sock.register(_WAKE)
        sock.started()
        server = ToolServer(str(sock.path), sock.secret, SystemClock(), CHILDREN)
        answer = await server.winter([])
        assert answer.truncated and len((answer.stdout + answer.stderr).encode()) == 65536
        leak = await server.winter(["leak"])
        assert leak.exit_code != 0 and _WAKE.token not in str(leak) and sock.secret not in str(leak)


async def test_deadline_covers_start_and_stops_descendants(tmp_path: Path) -> None:
    marker = tmp_path / "escaped"
    hub = _client(
        tmp_path,
        f"""import os, time
from pathlib import Path
if not os.fork():
    Path({str(marker)!r}).write_text("started")
    time.sleep(0.5)
    Path({str(marker)!r}).write_text("escaped")
time.sleep(60)
""",
    )
    async with WakeSocket(hub) as sock:
        sock.register(_WAKE)
        server = ToolServer(str(sock.path), sock.secret, SystemClock(), CHILDREN, timeout=0.3)
        assert (await server.winter([])).exit_code == 124
        assert not marker.exists()
        sock.started()
        assert (await server.winter([])).exit_code == 124
        await asyncio.sleep(0.5)
        assert marker.read_text() == "started"
