"""Claude Code's restricted turn, fresh or resumed."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from tempfile import NamedTemporaryFile

from winter_fleet.runner.harness.json_value import JsonObject
from winter_fleet.runner.harness.sentinel import SentinelLaunch, SentinelTurn

_TOOLS = ("WebSearch", "WebFetch", "mcp__winter__winter")


@contextmanager
def _command(turn: SentinelTurn) -> Generator[list[str]]:
    server = {
        "type": "stdio",
        "command": "winter-fleet",
        "args": ["runner", "sentinel-tool"],
        "env": {"WR_SENTINEL_SOCKET": str(turn.socket), "WR_SENTINEL_SECRET": turn.secret},
    }
    # A private sibling, never a file in the session's working directory or inline JSON in argv.
    with NamedTemporaryFile(mode="w", dir=turn.cwd.parent, suffix=".json", encoding="utf-8") as config:
        json.dump({"mcpServers": {"winter": server}}, config)
        config.flush()
        yield [
            turn.binary,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--resume" if turn.resume else "--session-id",
            turn.session_id,
            "--tools",
            ",".join(_TOOLS[:2]),
            "--strict-mcp-config",
            "--mcp-config",
            config.name,
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            *_TOOLS,
        ]


def _reported_tools(opening: JsonObject) -> tuple[str, ...]:
    if opening.get("type") != "system" or opening.get("subtype") != "init":
        return ()
    tools = opening.get("tools")
    if not isinstance(tools, list):
        return ()
    return tuple(tool if isinstance(tool, str) else "" for tool in tools)


CLAUDE_SENTINEL = SentinelLaunch(_command, _reported_tools, _TOOLS)
