"""Winter Fleet — hub, runner, and CLI for orchestrating fleets of coding agents.

One repo, one wheel: this package ships both daemons, the CLI, and the
embedded frontend. See the per-package READMEs and blizzard-context for the rules
this code is held to.
"""

from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError, distribution

# The train targeted by an editable source installation, independently of the last release cut.
_EDITABLE_VERSION = "0.7.0.dev0"

try:
    _dist = distribution("winter-fleet")
    _direct_url = json.loads(_dist.read_text("direct_url.json") or "{}")
    __version__ = _EDITABLE_VERSION if _direct_url.get("dir_info", {}).get("editable") is True else _dist.version
except PackageNotFoundError:  # pragma: no cover — an uninstalled source tree
    __version__ = "0.0.0+unknown"
