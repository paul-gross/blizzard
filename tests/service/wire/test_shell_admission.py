"""Registration and per-call shell opt-ins across the mock fleet wire."""

import pytest

from tests.service.wire.shell import drive, seed_shell
from tests.support.mock_fleet import http_hub_client, mock_hub, mock_runner, require_mock_fleet, service_gate
from tests.support.runner_join import add_runner
from tests.support.scaffolding import url_of
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.client import ClaimRequest

pytestmark = [pytest.mark.service, service_gate]


def test_quota_limited_client_skips_agent_head_with_full_snapshot() -> None:
    with mock_hub(require_mock_fleet()) as hub, http_hub_client(url_of(hub)) as client:
        review = {"executor": "runner", "prompt": "Review"}
        agent = hub.post("/_seed/chunk", json={"entry": "review", "nodes": {"review": review}}).json()["chunk_id"]
        verify = {"mode": "shell", "checks": [], "choices": [{"name": "pass", "to": "review"}]}
        mixed = hub.post("/_seed/chunk", json={"entry": "verify", "nodes": {"verify": verify, "review": review}})
        snapshot = (HarnessCapability(harness_id="claude", default=True),)
        client.register_runner("runner-parity", "ws", capabilities=snapshot, shell_checks=True)
        policy = QueueMatchPolicy.PASS_OVER
        assert client.peek_queue(snapshot, policy=policy, shell_checks=True)[0].chunk_id == agent
        assert not client.peek_queue([], policy=policy, shell_checks=True, shell_only=True)
        (entry,) = client.peek_queue(snapshot, policy=policy, shell_checks=True, shell_only=True)
        assert entry.chunk_id == mixed.json()["chunk_id"] and entry.shell_node and entry.position == 1


def test_real_client_must_still_be_registered_for_shell_at_claim() -> None:
    with mock_hub(require_mock_fleet()) as hub, http_hub_client(url_of(hub)) as client:
        chunk = seed_shell(hub)
        policy = QueueMatchPolicy.PASS_OVER
        client.register_runner("runner-parity", "ws")
        assert not client.peek_queue([], policy=policy, shell_checks=True)
        client.register_runner("runner-parity", "ws", shell_checks=True)
        assert not client.peek_queue([], policy=policy)
        (entry,) = client.peek_queue([], policy=policy, shell_checks=True)
        assert entry.chunk_id == chunk and entry.shell_node
        assert client.claim_route(ClaimRequest(chunk, "ws", ["e1"])).denied_incompatible
        client.register_runner("runner-parity", "ws")
        assert client.claim_route(ClaimRequest(chunk, "ws", ["e1"], shell_checks=True)).denied_incompatible


def test_mock_driver_legacy_omission_withdraws_support_and_preserves_held_route() -> None:
    bins = require_mock_fleet()
    with mock_hub(bins) as hub:
        chunk = seed_shell(hub)
        _, token = add_runner(hub, "shell-driver")
        headers = {"Authorization": f"Bearer {token}"}
        with mock_runner(bins, url_of(hub), token=token) as runner:
            drive(runner, "register", capabilities=[], shell_checks=True)
            assert not drive(runner, "peek")["response"]["entries"]
            assert not drive(runner, "peek-matched")["response"]["entries"]
            (entry,) = drive(runner, "peek-matched", shell_checks=True)["response"]["entries"]
            assert entry["shell_node"] and entry["chunk_id"] == chunk
            assert drive(runner, "claim", chunk_id=chunk)["status"] == 409
            drive(runner, "register", capabilities=[])
            assert drive(runner, "claim", chunk_id=chunk, shell_checks=True)["status"] == 409
            drive(runner, "register", capabilities=[], shell_checks=True)
            assert drive(runner, "claim", chunk_id=chunk, shell_checks=True)["claimed"]
            drive(runner, "register", capabilities=[])
            path = f"/api/fleet/chunks/{chunk}"
            assert hub.get(f"{path}/envelope", headers=headers).status_code == 409
            assert hub.post(f"{path}/route-token", headers=headers).status_code == 409
            drive(runner, "register", capabilities=[], shell_checks=True)
            assert hub.get(f"{path}/envelope", headers=headers).json()["node"]["mode"] == "shell"
