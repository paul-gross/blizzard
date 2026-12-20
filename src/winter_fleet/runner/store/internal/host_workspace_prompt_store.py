"""SQLAlchemy adapter for the runtime workspace-prompt override seam (package-private)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.harness.workspace_prompts import IWriteWorkspacePromptRepository
from winter_fleet.runner.store.schema import workspace_prompt
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "workspace_prompt"

_log = get_logger("winter_fleet.runner.store")


class WorkspacePromptStore:
    """Read-write runtime workspace-prompt override adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def workspace_prompt_override(self, workspace_id: str) -> str | None:
        rows = self._store.all(select(workspace_prompt.c.prompt).where(workspace_prompt.c.workspace_id == workspace_id))
        return str(rows[0].prompt) if rows else None

    def set_workspace_prompt(self, workspace_id: str, *, prompt: str, at: datetime) -> None:
        # Update, else insert under a savepoint; a writer losing the insert updates, so the last writer's prompt stands.
        update = (
            workspace_prompt.update()
            .where(workspace_prompt.c.workspace_id == workspace_id)
            .values(prompt=prompt, updated_at=at)
        )
        with self._store.begin() as conn:
            if not conn.execute(update).rowcount:
                try:
                    with conn.begin_nested():
                        conn.execute(
                            workspace_prompt.insert().values(workspace_id=workspace_id, prompt=prompt, updated_at=at)
                        )
                except IntegrityError:
                    conn.execute(update)
        _log.info("workspace prompt override set", workspace_id=workspace_id, length=len(prompt))

    def clear_workspace_prompt(self, workspace_id: str) -> bool:
        with self._store.begin() as conn:
            deleted = conn.execute(
                workspace_prompt.delete().where(workspace_prompt.c.workspace_id == workspace_id)
            ).rowcount
        _log.info("workspace prompt override cleared", workspace_id=workspace_id, existed=bool(deleted))
        return bool(deleted)


_workspace_prompt_store_conforms: type[IWriteWorkspacePromptRepository] = WorkspacePromptStore
