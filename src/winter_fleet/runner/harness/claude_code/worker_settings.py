"""The runner-owned worker hook file.

:class:`WorkerSettings` is the single source of its content; the commands its hooks run are
:mod:`winter_fleet.runner.harness.worker_hooks`'s. The file ships with the runner — nothing is
materialized into a project repo."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.runner.harness.claude_code.denials import CLAUDE_CODE_DENIED_TOOLS
from winter_fleet.runner.harness.worker_hooks import HEARTBEAT_HOOK_COMMAND, SESSION_END_HOOK_COMMAND


@adapter_model
@dataclass(frozen=True)
class WorkerSettings:
    """The worker hook set as a Claude Code settings document (the ``--settings`` file)."""

    heartbeat: str
    session_end: str

    @classmethod
    def of(cls) -> WorkerSettings:
        return cls(HEARTBEAT_HOOK_COMMAND, SESSION_END_HOOK_COMMAND)

    @property
    def document(self) -> dict[str, Any]:
        return {
            "hooks": {
                "PostToolUse": [
                    {"hooks": [{"type": "command", "command": self.heartbeat}]},
                ],
                "SessionEnd": [
                    {"hooks": [{"type": "command", "command": self.session_end}]},
                ],
            },
            "permissions": {"deny": list(CLAUDE_CODE_DENIED_TOOLS)},
            # Neutralizes an ambient user- or project-level `disableAllHooks: true`, which would
            # otherwise silence the two hooks above without any signal.
            "disableAllHooks": False,
        }

    @property
    def json(self) -> str:
        """The document rendered as the JSON written to disk."""
        return json.dumps(self.document, indent=2) + "\n"
