"""``blizzard-mock-data create`` as a live hub seeder.

A real, migrated hub proves what the offline-tested mock-data CLI can't: the drift guard
passes against the real schema, and a seeded row reads back through the hub's own API —
hosted with zero work sources, writing live to the daemon's sqlite, no restart.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path

import httpx2
import pytest

from tests.support.fleet_launchers import await_http, terminate
from tests.support.mock_fleet import require_mock_fleet, service_gate
from tests.support.scaffolding import LISTENING_FILE, await_listening_url, listening_args, spawn_daemon

pytestmark = [pytest.mark.service, service_gate]


def _require_mock_data_binary() -> Path:
    """The provisioned sibling ``blizzard-mock`` venv bin with ``blizzard-mock-data``,
    or skip.

    Distinct from :func:`~tests.support.mock_fleet.require_mock_fleet`'s hub/runner probe:
    this module drives the mock-data seeder specifically."""
    bin_dir = require_mock_fleet()
    if not (bin_dir / "blizzard-mock-data").is_file():
        pytest.skip(
            "no provisioned sibling blizzard-mock worktree with blizzard-mock-data (run `winter provision <env>`)"
        )
    return bin_dir


@contextlib.contextmanager
def _zero_work_source_hub(hub_dir: Path) -> Generator[httpx2.Client]:
    """Host a real hub with **zero** configured work sources.

    Mirrors ``tests.support.fleet_launchers.run_hub`` minus ``create_work_sources`` — every
    row here is seeded directly, never ingested, so no work source is needed."""
    service_bin = str(Path(sys.executable).parent / "winter-fleet")
    subprocess.run([service_bin, "hub", "init", str(hub_dir)], check=True, capture_output=True, text=True)
    log, listening = hub_dir / "daemon.log", hub_dir / LISTENING_FILE
    proc = spawn_daemon(
        [service_bin, "hub", "host", "--dir", str(hub_dir), "--host", "127.0.0.1", *listening_args(listening, 0)],
        log=log,
    )
    try:
        client = httpx2.Client(base_url=await_listening_url(proc, listening, log=log), timeout=30.0)
        try:
            await_http(proc, client, "/api/health", log=log)
            yield client
        finally:
            client.close()
    finally:
        terminate(proc)


def _mock_data(bin_dir: Path, *args: str) -> str:
    """Run one ``blizzard-mock-data`` invocation to completion and return its stdout.

    A short-lived one-shot CLI call, captured directly rather than sunk to a log file —
    this repo's own convention for one-shot subprocess calls."""
    result = subprocess.run([str(bin_dir / "blizzard-mock-data"), *args], check=True, capture_output=True, text=True)
    return result.stdout


def test_create_runner_seeds_a_declared_roster_that_reads_back_through_the_real_hub(tmp_path: Path) -> None:
    """A declared roster (fresh slug, 2h-old slug, never-sampled slug with a miss) plus an
    undeclared slug's own sample reads back through the real hub's ``GET /api/runners/{id}``
    with no restart: one member per declared slug, the undeclared slug absent."""
    bin_dir = _require_mock_data_binary()
    hub_dir = tmp_path / "hub"
    runner_id = "runner-roster-seed"
    with _zero_work_source_hub(hub_dir) as hub:
        _mock_data(
            bin_dir,
            "create",
            "runner",
            "--store",
            "hub",
            "--dir",
            str(hub_dir),
            "--runner-id",
            runner_id,
            "--subscription",
            "fresh",
            "Fresh",
            "provider-a",
            "--subscription",
            "aged",
            "Aged",
            "provider-b",
            "--subscription",
            "never",
            "Never",
            "provider-c",
            "--sample",
            "fresh",
            "60",
            "--sample",
            "aged",
            "7200",
            "--miss",
            "never",
            "0",
            "endpoint_unreachable",
            "--sample",
            "retired",
            "300",
        )

        resp = hub.get(f"/api/runners/{runner_id}")
        assert resp.status_code == 200, resp.text
        members = {s["slug"]: s for s in resp.json()["subscriptions"]}
        assert set(members) == {"fresh", "aged", "never"}, sorted(members)

        assert members["fresh"]["sampled_at"] is not None, members["fresh"]
        assert members["fresh"]["condition"] is None, members["fresh"]

        assert members["aged"]["sampled_at"] is not None, members["aged"]
        assert members["aged"]["condition"] is None, members["aged"]

        assert members["never"]["sampled_at"] is None, members["never"]
        assert members["never"]["miss_reason"] == "endpoint_unreachable", members["never"]
        assert members["never"]["missed_at"] is not None, members["never"]


def test_create_garden_proposal_seeds_a_proposal_citing_no_findings(tmp_path: Path) -> None:
    """``create garden-proposal`` seeds a garden proposal with no findings — the
    board's manual no-findings case needs one against a real hub, and this verb composes
    that shape without a hand-built API call."""
    bin_dir = _require_mock_data_binary()
    hub_dir = tmp_path / "hub"
    with _zero_work_source_hub(hub_dir) as hub:
        proposal_id = _mock_data(
            bin_dir,
            "create",
            "garden-proposal",
            "--store",
            "hub",
            "--dir",
            str(hub_dir),
            "--routine",
            "nightly",
            "--class",
            "mechanize",
            "--title",
            "a mock-data-seeded proposal",
            "--body",
            "its body",
        ).strip()

        resp = hub.get("/api/garden-proposals")
        assert resp.status_code == 200, resp.text
        proposals = {p["proposal_id"]: p for p in resp.json()["proposals"]}
        assert proposal_id in proposals, sorted(proposals)
        proposal = proposals[proposal_id]
        assert proposal["routine_name"] == "nightly", proposal
        assert proposal["class"] == "mechanize", proposal
        assert proposal["title"] == "a mock-data-seeded proposal", proposal
        assert proposal["body"] == "its body", proposal
        assert proposal["findings"] == [], proposal
        assert proposal["closure"] is None, proposal
