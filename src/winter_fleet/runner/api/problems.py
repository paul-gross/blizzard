"""The problem body a runner route refuses with, and the dependency that refuses a worker's lease token on a route a
runner session owns."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import CommonProblemMembers

PROBLEM_MEDIA_TYPE = "application/problem+json"


def reject_worker_credential(request: Request) -> None:
    # An ungated host grants implicit human authority, but a presented lease token
    # identifies the worker lane, not an implicit human caller.
    if presented_lease_token(request) is not None:
        raise HTTPException(status_code=401, detail="runner session required")


class RunnerProblem(WireModel):
    type: str
    title: str
    status: int
    detail: str
    code: str


def problem(
    status: int, code: str, message: str, *, model: type[RunnerProblem] = RunnerProblem, **members: object
) -> JSONResponse:
    """A ``model`` problem response for ``code``, carrying ``members`` beside the common ones."""
    return JSONResponse(
        status_code=status,
        content=model.model_validate(
            {
                "type": f"urn:blizzard:problem:{code.replace('_', '-')}",
                "title": code.replace("_", " "),
                "status": status,
                "detail": message,
                "code": code,
                **members,
            }
        ).model_dump(mode="json"),
        media_type=PROBLEM_MEDIA_TYPE,
    )


def problem_body(body: CommonProblemMembers[Any, Any], status: int) -> JSONResponse:
    """A wire problem model's response, for a refusal whose released body does not fit :class:`RunnerProblem`."""
    return JSONResponse(status_code=status, content=body.problem_dump(), media_type=PROBLEM_MEDIA_TYPE)


def problem_media(*models: type[BaseModel]) -> dict[str, Any]:
    """An operation's response ``content`` declaring ``models`` as its problem media."""
    refs = [{"$ref": f"#/components/schemas/{model.__name__}"} for model in models]
    return {PROBLEM_MEDIA_TYPE: {"schema": refs[0] if len(refs) == 1 else {"anyOf": refs}}}


#: The response ``content`` of a refusal :func:`problem` serves.
RUNNER_PROBLEM_MEDIA: dict[str, Any] = problem_media(RunnerProblem)
#: A ``422``'s other variant: FastAPI's own request validation, which stays ``application/json``.
VALIDATION_ERROR_MEDIA: dict[str, Any] = {
    "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
}
