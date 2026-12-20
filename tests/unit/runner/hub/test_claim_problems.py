"""The runner dispatches claims only on canonical problem types."""

import httpx2
import pytest

from winter_fleet.runner.hub.client import ClaimRequest, HubClientError, RouteClaimOutcome
from winter_fleet.runner.hub.internal.http_hub import HttpHubClient
from winter_fleet.runner.lifecycle.model import ClaimVerdict, claim_denial_fields, claim_disposition, claim_verdict
from winter_fleet.wire import route


def claim(body: object, status: int = 409) -> RouteClaimOutcome:
    client = HttpHubClient(
        httpx2.Client(
            base_url="http://hub", transport=httpx2.MockTransport(lambda _: httpx2.Response(status, json=body))
        )
    )
    return client.claim_route(ClaimRequest(chunk_id="ch", workspace_id="ws", environment_ids=[]))


def problem(kind: str, **extra: object) -> dict[str, object]:
    return {"type": kind, "title": "Refused", "detail": "explanation", "instance": "/routes", "status": 409, **extra}


@pytest.mark.parametrize(
    ("kind", "field", "extra"),
    [
        (route.CLAIM_CONFLICT, "conflict", {}),
        (route.CLAIM_TERMINAL, "denied_terminal", {"chunk_status": "done"}),
        (route.CLAIM_NOT_READY, "denied_terminal", {"chunk_status": "not_ready"}),
        (route.CLAIM_DEPENDENCY, "denied_dependency", {}),
        (route.CLAIM_INCOMPATIBLE, "denied_incompatible", {"reason": "targets"}),
        (route.CLAIM_PAUSED, "denied_paused", {}),
        (route.CLAIM_RUNNER_RETIRED, "denied_paused", {}),
        (route.CLAIM_RUNNER_UNREGISTERED, "denied_paused", {}),
        (route.CLAIM_RUNNER_VERSION_REFUSED, "denied_paused", {}),
    ],
)
def test_canonical_types(kind: str, field: str, extra: dict[str, object]) -> None:
    result = claim(problem(kind, **extra), status=418)
    outcome = getattr(result, field)
    assert outcome is not None
    assert outcome.detail == "explanation"
    if field == "denied_terminal":
        assert outcome.status == extra["chunk_status"]
    if field == "denied_incompatible":
        assert str(outcome.reason) == "targets"


@pytest.mark.parametrize(
    "body",
    [
        {"chunk_id": "ch", "held_by_runner_id": "r"},
        {"status": "done", "chunk_id": "ch"},
        {"type": None, "chunk_id": "ch"},
        {"type": "urn:unknown", "chunk_id": "ch"},
        problem(route.CLAIM_TERMINAL),
        problem(route.CLAIM_INCOMPATIBLE),
    ],
)
def test_untyped_unknown_and_malformed_are_failures(body: object) -> None:
    with pytest.raises(HubClientError):
        claim(body)


@pytest.mark.parametrize("status", [500, 503])
@pytest.mark.parametrize("body", [problem(route.CLAIM_CONFLICT), problem(route.CLAIM_TERMINAL)])
def test_server_errors_remain_ambiguous_even_with_claim_problem_bodies(status: int, body: object) -> None:
    with pytest.raises(HubClientError, match=str(status)):
        claim(body, status=status)


def test_canonical_denials_reach_lifecycle_with_diagnostics() -> None:
    terminal = claim(problem(route.CLAIM_NOT_READY, chunk_status="not_ready"))
    assert claim_verdict(terminal) is ClaimVerdict.NOT_CLAIMABLE
    assert claim_denial_fields(terminal) == {"status": "not_ready", "detail": "explanation"}
    incompatible = claim(problem(route.CLAIM_INCOMPATIBLE, reason="targets"))
    assert claim_verdict(incompatible) is ClaimVerdict.INCOMPATIBLE
    assert claim_denial_fields(incompatible) == {"reason": "targets", "detail": "explanation"}
    assert claim_disposition(ClaimVerdict.INCOMPATIBLE, strict=False).keep_filling
    paused = claim(problem(route.CLAIM_PAUSED))
    assert not claim_disposition(claim_verdict(paused), strict=False).keep_filling
