"""Private working directory held across the turns of one sentinel conversation."""

from __future__ import annotations

import shutil
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def conversation_directory(runner_data: Path, conversation_id: str) -> Generator[Path]:
    """Create a fresh directory, never adopting or deleting an existing conversation."""
    if not conversation_id or conversation_id == ".." or Path(conversation_id).name != conversation_id:
        raise ValueError("expected a single conversation id")
    root = runner_data / "sentinels"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("sentinels directory cannot be a symlink")
    directory = root / conversation_id
    directory.mkdir(mode=0o700)
    try:
        yield directory
    finally:
        shutil.rmtree(directory)
