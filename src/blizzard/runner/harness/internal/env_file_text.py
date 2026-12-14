"""The filesystem reader behind ``IEnvFileText``: a ``[worker] env_file``'s text, read at each worker launch."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from blizzard.foundation.roles import collaborator
from blizzard.runner.process.child_env import IEnvFileText


@collaborator
@dataclass(frozen=True)
class EnvFileText(IEnvFileText):
    def read(self, path: str) -> str:
        return Path(path).read_text(encoding="utf-8")
