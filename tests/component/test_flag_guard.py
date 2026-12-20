"""What a flag hides while it is off, on both daemons: the route guard and the ``404`` body a held route serves
against the one its OpenAPI entry declares (``bzh:flag-hides-behavior``). A runner's guard holds a route on its
runner's lane, reading that runner's flags."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from tests.support.config_inputs import create_hub_app, create_runner_app
from tests.support.flag_guard import REGISTRY
from tests.support.flag_guard import flags_for as _flags
from tests.support.refusal_observation import declared_refusal_mismatches
from tests.support.runner_client import sole_runner_id
from winter_fleet.foundation.flags import FlagRegistry, Flags, FlagSide, resolve_flags
from winter_fleet.hub.api.flag_guard import flag_guard as hub_flag_guard
from winter_fleet.hub.config import HubConfig
from winter_fleet.runner.api.flag_guard import flag_guard as runner_flag_guard
from winter_fleet.runner.api.wiring import bind_runner
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.route_paths import RUNNER_ROUTE_PREFIX, runner_prefix
from winter_fleet.wire.flags import FLAG_OFF, FlagOff, FlagOffProblem, HubFlagOffProblem


def _router(guard: Any, name: str) -> APIRouter:
    router = APIRouter()

    @router.get("/api/held", **guard(name))
    def held() -> dict[str, str]:
        return {"held": "yes"}

    return router


def _mount(app: FastAPI, router: APIRouter, **include: Any) -> FastAPI:
    """Mount ``router`` ahead of the catch-all web mount, which would otherwise answer its path."""
    before = len(app.router.routes)
    app.include_router(router, **include)
    added = app.router.routes[before:]
    app.router.routes[:] = [*added, *app.router.routes[:before]]
    return app


def _hub(flags: Flags) -> FastAPI:
    config = HubConfig(
        root=Path("."),
        db_url="sqlite://",
        flags=flags.values,
        flag_registry=FlagRegistry.parse(REGISTRY, "fixture"),
    )
    app = create_hub_app(config)
    return _mount(app, _router(hub_flag_guard, "hub-thing"))


def _on_runner_lane(app: FastAPI, router: APIRouter) -> FastAPI:
    """Mount ``router`` on ``app``'s runner lane, where a held route reads its runner's flags."""
    return _mount(app, router, prefix=RUNNER_ROUTE_PREFIX, dependencies=[Depends(bind_runner)])


def _runner(flags: Flags) -> FastAPI:
    app = create_runner_app(RunnerConfig(root=Path("."), db_url="sqlite://"), flags=flags)
    return _on_runner_lane(app, _router(runner_flag_guard, "runner-thing"))


_FLEET_REGISTRY = """
[flag.fleet-thing]
owner = "initiative:a-fleet-thing"
summary = "A fleet capability"
scope = "fleet"
default = "off"
"""


def test_a_runners_guard_reads_that_runners_flags_over_the_hosts(tmp_path: Path) -> None:
    host_flags = resolve_flags(FlagRegistry.parse(_FLEET_REGISTRY, "fixture"), "runner", {}).flags
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url="sqlite://"), flags=host_flags)
    _on_runner_lane(app, _router(runner_flag_guard, "fleet-thing"))

    with TestClient(app) as client:
        (child,) = app.state.host_free_runners
        assert client.get(_path(app, "/api/held")).status_code == 404
        child.resolver.get(FlagsHolder).apply_fleet_answer({"fleet-thing": True})
        assert client.get(_path(app, "/api/held")).status_code == 200


def _serves_runners(app: FastAPI) -> bool:
    return getattr(app.state, "host_resolver", None) is not None


def _path(app: FastAPI, path: str) -> str:
    """``path`` as ``app`` serves it: under its sole runner's prefix on a runner app."""
    return runner_prefix(sole_runner_id(app)) + path if _serves_runners(app) else path


def _declared_path(app: FastAPI, path: str) -> str:
    """``path`` as ``app``'s OpenAPI document declares it: under the runner prefix on a runner app."""
    return RUNNER_ROUTE_PREFIX + path if _serves_runners(app) else path


def _declared_404(app: FastAPI) -> dict[str, Any]:
    return app.openapi()["paths"][_declared_path(app, "/api/held")]["get"]["responses"]["404"]


@pytest.mark.parametrize(("build", "side", "flag"), [(_hub, "hub", "hub-thing"), (_runner, "runner", "runner-thing")])
def test_a_held_route_is_declared_answers_404_with_the_flag_while_off_and_answers_once_on(
    build: Any, side: FlagSide, flag: str
) -> None:
    off = build(_flags(side))
    declared = _declared_404(off)
    assert declared == _declared_404(build(_flags(side, **{flag: True})))
    served = TestClient(off).get(_path(off, "/api/held"))
    assert served.status_code == 404
    assert served.headers["content-type"] == "application/problem+json"
    assert served.json()["type"] == FLAG_OFF
    model = HubFlagOffProblem if side == "hub" else FlagOffProblem
    assert declared_refusal_mismatches(off.openapi(), served, "get", _declared_path(off, "/api/held"), 404, model) == []
    body = served.json()
    if side == "hub":
        assert body["flag"] == flag
        assert body["detail"] == FlagOff.of(flag).message
    else:
        assert body["detail"] == FlagOff.of(flag).model_dump()

    held_on = build(_flags(side, **{flag: True}))
    on = TestClient(held_on).get(_path(held_on, "/api/held"))
    assert (on.status_code, on.json()) == (200, {"held": "yes"})


@pytest.mark.parametrize(("build", "side"), [(_hub, "hub"), (_runner, "runner")])
def test_a_guard_keeps_the_dependencies_and_responses_a_route_already_declares(build: Any, side: FlagSide) -> None:
    flag = "hub-thing" if side == "hub" else "runner-thing"
    guard = hub_flag_guard if side == "hub" else runner_flag_guard
    seen: list[str] = []

    def own() -> None:
        seen.append("own")

    router = APIRouter()

    @router.get("/api/own", **guard(flag, dependencies=[Depends(own)], responses={409: {"description": "Conflict"}}))
    def own_route() -> dict[str, str]:
        return {"held": "yes"}

    built = build(_flags(side, **{flag: True}))
    app = _on_runner_lane(built, router) if side == "runner" else _mount(built, router)
    assert TestClient(app).get(_path(app, "/api/own")).status_code == 200
    assert seen == ["own"]
    responses = app.openapi()["paths"][_declared_path(app, "/api/own")]["get"]["responses"]
    assert {"404", "409"} <= set(responses)
