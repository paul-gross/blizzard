"""Render a hub-authored problem model as an ``application/problem+json`` response."""

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from winter_fleet.hub.api.problem_declarations import declared_problem_variants
from winter_fleet.wire.problem import ProblemDetails

PROBLEM_MEDIA_TYPE = "application/problem+json"


def _require_problem(problem: object) -> None:
    if not isinstance(problem, ProblemDetails):
        raise TypeError("problem must be ProblemDetails")


def problem_response(
    problem: ProblemDetails[Any],
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Render the wire model without inventing or dropping its fields."""
    _require_problem(problem)
    content = problem.problem_dump()
    path = urlsplit(problem.instance).path
    content["instance"] = path if path.startswith("/") and not path.startswith("//") else "/"
    return JSONResponse(
        content=content,
        status_code=problem.status,
        headers=headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def declared_problem_response(
    request: Request, problem: ProblemDetails[Any], *, headers: Mapping[str, str] | None = None
) -> JSONResponse | None:
    """The problem response when the request's operation declares this variant at its status, else ``None``."""
    response = problem_response(problem, headers=headers)
    if type(problem) in declared_problem_variants(request).get(response.status_code, ()):
        return response
    return None
