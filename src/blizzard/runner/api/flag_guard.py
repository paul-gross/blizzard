"""The runner's route guard: one declaration holds a ``/runners/{id}`` route behind that runner's flag
(``bzh:flag-hides-behavior``).

``@router.get("/x", **flag_guard("name"))`` adds the dependency that raises while the flag is off and the ``404`` the
route's OpenAPI entry declares; the app's one handler serves it as a :class:`~blizzard.wire.flags.FlagOff`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from blizzard.foundation.flags import FlagOffError
from blizzard.runner.hub.flags import FlagsHolder
from blizzard.wire.flags import FlagOff, FlagOffResponse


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
        "responses": {**(responses or {}), status.HTTP_404_NOT_FOUND: {"model": FlagOffResponse}},
    }


def refuse_flag_off(request: Request, exc: Exception) -> JSONResponse:
    """Answer a held route while its flag is off: ``404`` with the code ``flag_off`` naming the flag."""
    assert isinstance(exc, FlagOffError)
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": FlagOff.of(exc.flag).model_dump()})
