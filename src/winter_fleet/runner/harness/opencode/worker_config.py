"""The runner-owned OpenCode permission/plugin document (execution spec).

Written beside ``worker-settings.json`` in the runtime root, and supplied to a spawned worker
through ``OPENCODE_CONFIG``/``OPENCODE_CONFIG_CONTENT`` ("configuration_isolation"). Renders
both halves of the document: the permission denials (`question`) and the ``plugins`` naming
the heartbeat/``shell.env`` plugin — one document, never two."""

from __future__ import annotations

import json
from pathlib import Path

from winter_fleet.runner.harness.json_value import JsonObject
from winter_fleet.runner.harness.opencode.shapes import parse_worker_config
from winter_fleet.runner.process.child_env import DEFAULT_WORKER_SHELL

# A headless worker has no one to answer `question`; `winter runner ask` replaces it, so deny rather than hang.
_UNATTENDED_DENIALS: dict[str, str] = {"question": "deny"}


def render_worker_config(*, shell: str = DEFAULT_WORKER_SHELL, plugins: tuple[str, ...] = ()) -> JsonObject:
    """The runner-owned permission/plugin document, validated against the exact shape
    :func:`opencode.shapes.parse_worker_config` accepts before anything writes it to disk —
    a malformed document must fail here, never as an unexplained provider result."""
    document: JsonObject = {
        "$schema": "https://opencode.ai/config.json",
        "permission": dict(_UNATTENDED_DENIALS),
        "plugin": list(plugins),
        "shell": shell,
    }
    parse_worker_config(document)
    return document


def write_worker_config(path: Path, *, shell: str = DEFAULT_WORKER_SHELL, plugins: tuple[str, ...] = ()) -> JsonObject:
    """Render and persist the document at ``path``, overwriting any existing file."""
    document = render_worker_config(shell=shell, plugins=plugins)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return document


__all__ = ["render_worker_config", "write_worker_config"]
