"""The runner's route guard: one declaration holds a ``/runners/{id}`` route behind that runner's flag
(``bzh:flag-hides-behavior``).

``@router.get("/x", **flag_guard("name"))`` adds the dependency that raises while the flag is off and the ``404`` the
route's OpenAPI entry declares; the app's one handler serves it as a
:class:`~winter_fleet.wire.flags.FlagOffProblem`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from winter_fleet.foundation.flags import FlagOffError
from winter_fleet.runner.api.problems import problem_body, problem_media
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.wire.flags import FLAG_OFF, FlagOff, FlagOffProblem


def flag_guard(
    name: str, *, dependencies: Sequence[Any] = (), responses: Mapping[int | str, Any] | None = None
) -> dict[str, Any]:
    """The route keyword arguments that hold a ``/runners/{id}`` route behind its runner's flag ``name``, after the
    route's own ones."""

    @inject_sync
    def hold(flags: FromDishka[FlagsHolder]) -> None:
        flags.current().require_on(name)

    return {
        "dependencies": [*dependencies, Depends(hold)],
        "responses": {
            **(responses or {}),
            status.HTTP_404_NOT_FOUND: {
                "description": "The route is held behind a flag that is off.",
                "content": problem_media(FlagOffProblem),
            },
        },
    }


def refuse_flag_off(request: Request, exc: Exception) -> JSONResponse:
    """Answer a held route while its flag is off: a ``404`` problem whose ``detail`` is the ``flag_off`` object naming
    the flag."""
    assert isinstance(exc, FlagOffError)
    refusal = FlagOffProblem(
        type=FLAG_OFF,
        title="Not available yet",
        detail=FlagOff.of(exc.flag),
        instance=request.url.path,
        status=status.HTTP_404_NOT_FOUND,
    )
    return problem_body(refusal, status.HTTP_404_NOT_FOUND)
