"""The host's workspace-prompt endpoint — ``GET``/``PUT``/``DELETE /api/host/workspaces/{workspace_id}/prompt``.

The prompt is the workspace record's ``prompt``, ``prompt_file`` and ``prompt_package`` settings: ``GET`` returns the
prompt they resolve to, ``PUT`` sets ``prompt`` and returns the other two to their defaults, and ``DELETE`` returns
all three to their defaults. Each write is the record's own edit at its current revision, on the human lane the
host's reads share rather than behind a superuser session. A workspace the host holds no record of answers ``404``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from blizzard.foundation.host_record_kind import RecordKind
from blizzard.runner.api.federation import require_human_api
from blizzard.runner.api.host_records import record_write
from blizzard.runner.api.problems import problem
from blizzard.runner.auth.session import RunnerSession
from blizzard.runner.config import RunnerConfig
from blizzard.runner.config_table import ConfigError
from blizzard.runner.host_config import record_prompt
from blizzard.runner.host_records.model import HostRecord, RecordUnknown
from blizzard.runner.host_records.prompt import PromptChange
from blizzard.runner.host_records.service import HostRecordService, HostRecordServices
from blizzard.runner.hosting.model import API
from blizzard.wire.runner_host import WorkspacePromptResponse

router = APIRouter(prefix="/api/host/workspaces/{workspace_id}", tags=["host"])


class WorkspacePromptReplacement(BaseModel):
    """A replacement workspace prompt — taken up with no restart at the host's next pass, by every spawn after it."""

    prompt: str


_PROBLEM = {"application/problem+json": {"schema": {"$ref": "#/components/schemas/RunnerProblem"}}}
_SETTINGS_PROBLEM = {"application/problem+json": {"schema": {"$ref": "#/components/schemas/SettingsProblem"}}}
_READ: dict[int | str, dict[str, Any]] = {
    404: {"description": "The host holds no record of the workspace", "content": _PROBLEM},
    409: {"description": "The workspace's prompt does not resolve", "content": _PROBLEM},
}
_WRITE: dict[int | str, dict[str, Any]] = {
    **_READ,
    409: {
        "description": "The workspace's prompt does not resolve, or another write moved the record first",
        "content": {
            "application/problem+json": {
                "schema": {
                    "anyOf": [
                        {"$ref": "#/components/schemas/RunnerProblem"},
                        {"$ref": "#/components/schemas/SettingsProblem"},
                    ]
                }
            }
        },
    },
    422: {
        "description": "The host file would fail at boot with it, or the request is malformed",
        "content": {
            **_SETTINGS_PROBLEM,
            "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}},
        },
    },
}


def _response(root: Path, record: HostRecord) -> WorkspacePromptResponse | JSONResponse:
    try:
        effective = record_prompt(record, root)
    except ConfigError as exc:
        return problem(409, "prompt_unresolved", str(exc))
    return WorkspacePromptResponse(prompt=effective.prompt, source=effective.source)


def _write(
    records: HostRecordService, root: Path, workspace_id: str, change: PromptChange, session: RunnerSession
) -> WorkspacePromptResponse | JSONResponse:
    def write(service: HostRecordService) -> HostRecord:
        record = service.held(workspace_id)
        return service.edit(
            record, change.sets, change.unsets, if_match=record.revision, actor=session.username, door=API
        )

    return record_write(write, records, lambda written: _response(root, written))


@router.get("/prompt", response_model=WorkspacePromptResponse, responses=_READ)
@inject_sync
def read_workspace_prompt(
    workspace_id: str, records: FromDishka[HostRecordServices], config: FromDishka[RunnerConfig]
) -> WorkspacePromptResponse | JSONResponse:
    """The effective spawn preamble prompt the workspace's record resolves to."""
    try:
        record = records[RecordKind.WORKSPACE].held(workspace_id)
    except RecordUnknown as exc:
        return problem(404, "workspace_unknown", str(exc))
    return _response(config.root, record)


@router.put("/prompt", response_model=WorkspacePromptResponse, responses=_WRITE)
@inject_sync
def replace_workspace_prompt(
    workspace_id: str,
    request_body: WorkspacePromptReplacement,
    session: Annotated[RunnerSession, Depends(require_human_api)],
    records: FromDishka[HostRecordServices],
    config: FromDishka[RunnerConfig],
) -> WorkspacePromptResponse | JSONResponse:
    """Set the workspace's ``prompt``, returning ``prompt_file`` and ``prompt_package`` to their defaults — the host's
    next pass rebuilds the workspace, and every spawn after it reads the new prompt."""
    change = PromptChange.stating("prompt", request_body.prompt)
    return _write(records[RecordKind.WORKSPACE], config.root, workspace_id, change, session)


@router.delete("/prompt", response_model=WorkspacePromptResponse, responses=_WRITE)
@inject_sync
def clear_workspace_prompt(
    workspace_id: str,
    session: Annotated[RunnerSession, Depends(require_human_api)],
    records: FromDishka[HostRecordServices],
    config: FromDishka[RunnerConfig],
) -> WorkspacePromptResponse | JSONResponse:
    """Return the workspace's three prompt settings to their defaults, so it carries no standing prompt — the host's
    next pass rebuilds the workspace, and every spawn after it carries none."""
    return _write(records[RecordKind.WORKSPACE], config.root, workspace_id, PromptChange.cleared(), session)
