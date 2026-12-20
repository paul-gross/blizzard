"""The selftest job resource — ``POST``/``GET /api/selftests``.

The adapter-drift canary as a resource with a result, not an RPC verb: POST mints a run
and returns immediately, with the checks off the request thread; GET re-reads it. No
store is needed on this path, so an empty harness registry answers 422 naming no
configured harnesses, exactly as a real misconfiguration would."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, status
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from winter_fleet.runner.api.problems import RUNNER_PROBLEM_MEDIA, VALIDATION_ERROR_MEDIA, problem
from winter_fleet.runner.api.wiring import require_bound
from winter_fleet.runner.harness.registry import IHarnessSelfTestRegistry, UnavailableHarnessError, UnknownHarnessError
from winter_fleet.runner.selftest.model import SelfTestRun
from winter_fleet.runner.selftest.service import SelfTestService
from winter_fleet.runner.stores import IRunnerBinding
from winter_fleet.wire.runner_selftest import SelfTestCheckView, SelfTestView

router = APIRouter(prefix="/api", tags=["runner"])


class SelfTestStartRequest(BaseModel):
    """Which coding harness to run the canary against."""

    harness: str


def _view(run: SelfTestRun) -> SelfTestView:
    return SelfTestView(
        id=run.id,
        harness=run.harness,
        status=run.status,
        settled=run.settled(),
        checks=[SelfTestCheckView(name=c.name, passed=c.passed, detail=c.detail) for c in run.checks],
        error=run.error,
    )


@router.post(
    "/selftests",
    response_model=SelfTestView,
    status_code=status.HTTP_201_CREATED,
    responses={
        422: {
            "description": "No configured coding harness has the requested id, or the request is invalid.",
            "content": {**RUNNER_PROBLEM_MEDIA, **VALIDATION_ERROR_MEDIA},
        },
        503: {
            "description": "The requested harness is known but unavailable, or the runner's store is bound to no"
            " runner id to record the result for."
        },
    },
)
@inject_sync
def start_selftest(
    request_body: SelfTestStartRequest,
    service: FromDishka[SelfTestService],
    harnesses: FromDishka[IHarnessSelfTestRegistry],
    binding: FromDishka[IRunnerBinding],
) -> SelfTestView | JSONResponse:
    """Mint a selftest run against ``harness`` and begin it off the request thread."""
    try:
        adapter = harnesses.self_test(request_body.harness)
    except UnknownHarnessError as exc:
        known = ", ".join(exc.known) or "(none configured)"
        return problem(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "unknown_harness",
            f"unknown coding harness {exc.harness_id!r} — configured harnesses: {known}",
        )
    except UnavailableHarnessError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    require_bound(binding)
    return _view(service.start(request_body.harness, adapter))


@router.get("/selftests/{selftest_id}", response_model=SelfTestView)
@inject_sync
def get_selftest(selftest_id: str, service: FromDishka[SelfTestService]) -> SelfTestView:
    """Read back a selftest run's current state."""
    run = service.get(selftest_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no selftest run {selftest_id}")
    return _view(run)
