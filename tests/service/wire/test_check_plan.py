"""Check plans over both directions of the real/mock boundary."""

from dataclasses import replace
from pathlib import Path

import pytest

from tests.service.wire.shell import drive, seed_shell
from tests.support.fleet_launchers import run_hub
from tests.support.mock_fleet import http_hub_client, mock_hub, mock_runner, require_mock_fleet, service_gate
from tests.support.runner_join import add_runner
from tests.support.scaffolding import url_of
from winter_fleet.runner.hub.check_plan import Candidate, PlanRequest
from winter_fleet.runner.hub.client import CheckPlanRefused

pytestmark = [pytest.mark.service, service_gate]


def test_client_reads_ordered_snapshot_only_for_current_lease() -> None:
    bins = require_mock_fleet()
    with mock_hub(bins) as hub:
        chunk = seed_shell(hub)
        _, token = add_runner(hub, "shell-driver")
        with mock_runner(bins, url_of(hub), token=token) as runner, http_hub_client(url_of(hub), token=token) as client:
            drive(runner, "register", shell_checks=True)
            claim = drive(runner, "claim", chunk_id=chunk, shell_checks=True)
            request = PlanRequest(claim["response"]["route_token"], claim["lease_id"], claim["epoch"], "verify")
            plan = client.check_plan(chunk, request)
            assert plan.timeout_seconds == 42
            assert plan.candidates == (
                Candidate("test", "make test", "always", None, (), None, timeout_seconds=15),
                Candidate("build", "make build", "always", None, (), None, timeout_seconds=90),
            )
            assert drive(runner, "check-plan", chunk_id=chunk)["headers"]["cache-control"] == "no-store"
            for stale in (
                replace(request, epoch=0),
                replace(request, lease_id="other"),
                replace(request, from_node_id="other"),
            ):
                with pytest.raises(CheckPlanRefused, match="409"):
                    client.check_plan(chunk, stale)
            with pytest.raises(CheckPlanRefused, match="403"):
                client.check_plan(chunk, replace(request, route_token="wrong"))


def test_mock_driver_sees_real_hub_refusal(tmp_path: Path, refused_url: str) -> None:
    bins = require_mock_fleet()
    with run_hub(tmp_path / "hub", refused_url) as hub, mock_runner(bins, url_of(hub)) as runner:
        result = drive(
            runner,
            "check-plan",
            chunk_id="ch_missing",
            route_token="secret",
            lease_id="missing",
            epoch=1,
            from_node_id="verify",
        )
        assert result["status"] == 404, result
        assert result["response"]["type"] == "urn:blizzard:problem:chunk-not-found"
        assert "secret" not in str(result)
