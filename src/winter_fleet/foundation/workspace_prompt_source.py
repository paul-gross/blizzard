"""Where a workspace's effective prompt comes from — one definition."""

from __future__ import annotations

from typing import Literal

#: A prompt resolved from the workspace's record: its settings state one (``config``), or none (``default``).
EffectivePromptSource = Literal["config", "default"]

#: Every source a prompt read may name: the effective ones, and an older host's override row.
WorkspacePromptSource = Literal["override", EffectivePromptSource]
