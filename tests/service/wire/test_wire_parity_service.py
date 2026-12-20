"""Wire-parity service tests: the real ``HttpHubClient``
driven against the mock hub's wire.

Proves three ``IHubClient`` endpoints are wire-compatible, plus one behavioral case
(env release on a chunk-unknown 404, commit ``68238d0``)."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest

from tests.support.fleet_launchers import REPO, runner_config
from tests.support.fleet_world import mint_world
from tests.support.mock_fleet import (
    http_hub_client,
    mock_hub,
    mock_hub_chunk_spec,
    poll_until,
    require_mock_fleet,
    service_gate,
)
from tests.support.runner_fakes import daemon_store
from tests.support.runner_join import fleet_headers
from tests.support.scaffolding import url_of
from tests.support.standalone import tick_standalone
from winter_fleet.foundation.fact_kinds import ESCALATION_RECORDED, QUESTION_ASKED
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.client import ClaimRequest, PushedFact

pytestmark = [pytest.mark.service, service_gate]

_WORK_REF_URL = f"{REPO}/issues/1"


def _seed(hub: httpx2.Client) -> str:
    resp = hub.post("/_seed/chunk", json=mock_hub_chunk_spec(_WORK_REF_URL))
    assert resp.status_code == 201, resp.text
    return resp.json()["chunk_id"]


# 1. The batch chunk-status read


def test_chunk_statuses_reads_a_seeded_chunk_and_omits_an_unknown_one() -> None:
    bin_dir = require_mock_fleet()
    with mock_hub(bin_dir) as hub, http_hub_client(url_of(hub)) as client:
        chunk_id = _seed(hub)

        found = client.chunk_statuses([chunk_id, "ch_unseeded"])

        assert set(found) == {chunk_id}  # the unknown id is silently absent, never a 404
        assert found[chunk_id].chunk_id == chunk_id


# 2. Escalation reporting, via the fact-push lane


def test_report_escalation_buffered_via_push_facts_lands_on_the_chunk_detail() -> None:
    """The escalation wire round trip through ``push_facts`` -> ``POST /api/fleet/events``
    — the runner's only path to it (``IHubClient.report_escalation`` had no callers and
    is gone). Real ingest is pinned by ``tests/component/test_store_and_forward.py``
    and ``tests/unit/runner/loop/test_loop.py``."""
    bin_dir = require_mock_fleet()
    with mock_hub(bin_dir) as hub, http_hub_client(url_of(hub)) as client:
        chunk_id = _seed(hub)

        ack = client.push_facts(
            [
                PushedFact(
                    seq=1,
                    kind=ESCALATION_RECORDED,
                    payload_text=json.dumps(
                        {
                            "chunk_id": chunk_id,
                            "epoch": 4,
                            "takeover_command": "cd /ws/e1 && claude --resume sess-1",
                            "wrapped_takeover_command": f"winter runner takeover {chunk_id} --dir /tmp/runner",
                        }
                    ),
                )
            ],
        )
        assert 1 in ack.applied, ack

        detail = hub.get(f"/api/fleet/chunks/{chunk_id}", headers=fleet_headers(hub))
        assert detail.status_code == 200, detail.text
        escalation = detail.json()["escalation"]
        assert escalation is not None, detail.text
        assert escalation["epoch"] == 4
        assert escalation["takeover_command"] == "cd /ws/e1 && claude --resume sess-1"
        assert escalation["wrapped_takeover_command"] == f"winter runner takeover {chunk_id} --dir /tmp/runner"


def test_push_facts_rejects_bad_payloads_and_lands_a_later_escalation() -> None:
    bin_dir = require_mock_fleet()
    with mock_hub(bin_dir) as hub, http_hub_client(url_of(hub)) as client:
        chunk_id = _seed(hub)
        payloads = [
            {"chunk_id": chunk_id},
            {"chunk_id": chunk_id, "epoch": "bad"},
            {"chunk_id": chunk_id, "epoch": 4, "future_field": True},
        ]
        ack = client.push_facts(
            [
                PushedFact(seq=seq, kind=ESCALATION_RECORDED, payload_text=json.dumps(payload))
                for seq, payload in enumerate(payloads, start=1)
            ]
        )
        assert ack.rejected == [1, 2]
        assert ack.applied == [3]
        assert ack.high_water == 3
        detail = hub.get(f"/api/fleet/chunks/{chunk_id}", headers=fleet_headers(hub))
        escalation = detail.json()["escalation"]
        assert escalation["epoch"] == 4
        assert escalation["takeover_command"] == ""
        assert escalation["wrapped_takeover_command"] == ""


# 3. Ask/answer through the mock hub


def test_question_ask_answer_round_trips_through_the_mock_hub() -> None:
    bin_dir = require_mock_fleet()
    with mock_hub(bin_dir) as hub, http_hub_client(url_of(hub)) as client:
        chunk_id = _seed(hub)
        question_id = f"parity-question-{uuid.uuid4().hex[:24]}"

        ack = client.push_facts(
            [
                PushedFact(
                    seq=1,
                    kind=QUESTION_ASKED,
                    payload_text=json.dumps(
                        {
                            "question_id": question_id,
                            "chunk_id": chunk_id,
                            "runner_id": "runner-parity",
                            "epoch": 1,
                            "question": "which way?",
                            "options": ["a", "b"],
                            "asked_at": "2026-07-21T00:00:00+00:00",
                        }
                    ),
                )
            ],
        )
        assert 1 in ack.applied, ack

        polled = client.get_question(question_id)
        assert polled.question_id == question_id
        assert polled.answered is False, polled

        answered = hub.post("/_seed/answer", json={"question_id": question_id, "answer": "a"})
        assert answered.status_code == 200, answered.text

        polled_again = client.get_question(question_id)
        assert polled_again.answered is True, polled_again
        assert polled_again.answer == "a"


# 4. The effective harness set on the claim envelope


def test_the_session_harness_set_reaches_the_real_hub_clients_claim_envelope() -> None:
    """``HttpHubClient.claim_route`` deserializes the mock hub's wire reply into a real
    :class:`~winter_fleet.wire.envelope.NodeConfig`; this proves ``session_harnesses`` parses
    off that reply rather than only that the mock's own JSON carries the key."""
    bin_dir = require_mock_fleet()
    with mock_hub(bin_dir) as hub, http_hub_client(url_of(hub)) as client:
        spec = mock_hub_chunk_spec(_WORK_REF_URL)
        spec["nodes"]["build"]["session_model"] = ["blizzard:basic"]
        spec["nodes"]["build"]["session_harnesses"] = ["claude", "codex"]
        resp = hub.post("/_seed/chunk", json=spec)
        assert resp.status_code == 201, resp.text
        chunk_id = resp.json()["chunk_id"]

        client.register_runner(
            "runner-parity", "ws1", capabilities=(HarnessCapability("claude", tiers=["blizzard:basic"], default=True),)
        )
        outcome = client.claim_route(ClaimRequest(chunk_id=chunk_id, workspace_id="ws1", environment_ids=["e1"]))

        assert outcome.claimed is not None, outcome
        assert outcome.claimed.envelope.node.session_harnesses == ["claude", "codex"]


# 5. Runner env-release on chunk-unknown (behavioral — the real runner loop)


def _tick_env() -> dict[str, str]:
    fenced = dict(os.environ)
    fenced["BLIZZARD_MOCK_HARNESS_FENCE"] = "1"
    return fenced


def _drive(config: RunnerConfig, fenced: dict[str, str], *, ticks: int, pause: float = 0.3) -> None:
    prior = dict(os.environ)
    os.environ.update(fenced)
    try:
        for _ in range(ticks):
            tick_standalone(config)
            time.sleep(pause)
    finally:
        os.environ.clear()
        os.environ.update(prior)


def _pending_outbound(config: RunnerConfig) -> int:
    engine = create_engine_from_url(config.db_url)
    try:
        return len(daemon_store(engine).pending_outbound())
    finally:
        engine.dispose()


def _bindings(config: RunnerConfig, chunk_id: str) -> list[EnvBinding]:
    engine = create_engine_from_url(config.db_url)
    try:
        return daemon_store(engine).bindings_for_chunk(chunk_id)
    finally:
        engine.dispose()


def test_runner_releases_held_environment_when_hub_reports_chunk_unknown(tmp_path: Path) -> None:
    """The env-release-on-404 path (commit ``68238d0``): a chunk-scoped 404
    is terminal, not transient — the runner releases every bound environment for the
    chunk. The mock's lever manufactures the 404 without deleting seeded state."""
    bin_dir = require_mock_fleet()
    workspace, _origins, _bare = mint_world(bin_dir, tmp_path / "scratch")
    fenced = _tick_env()

    with mock_hub(bin_dir) as hub:
        chunk_id = _seed(hub)
        config = runner_config(tmp_path / "runner", workspace, bin_dir, url_of(hub))

        # Drive until ADVANCE has buffered the build completion but PULL has not yet
        # flushed it — the runner still holds a live lease and bound environment.
        held = poll_until(
            lambda: _tick_then(config, fenced, lambda: _pending_outbound(config) >= 1),
            timeout=60.0,
        )
        assert held, "the completion never buffered (the mock worker did not run to completion)"
        assert _bindings(config, chunk_id), "no environment was bound to the chunk before the lever fires"

        # Arm the lever: the next chunk-identified GET (the reconcile sweep's ownership
        # check) reports this chunk unknown exactly once.
        armed = hub.post("/_levers/chunk_unknown", json={"chunk_id": chunk_id, "remaining": 1})
        assert armed.status_code == 200, armed.text

        _drive(config, fenced, ticks=1)

        assert _bindings(config, chunk_id) == [], (
            "the runner did not release the held environment after the hub reported the chunk unknown"
        )

        # Self-expiring (remaining=1, consumed above); the chunk's seeded state was never
        # deleted — it reads normally again, proof the 404 was manufactured.
        still_seeded = hub.get(f"/api/fleet/chunks/{chunk_id}", headers=fleet_headers(hub))
        assert still_seeded.status_code == 200, still_seeded.text


def _tick_then(config: RunnerConfig, fenced: dict[str, str], check: Callable[[], object]) -> bool:
    _drive(config, fenced, ticks=1)
    return bool(check())
