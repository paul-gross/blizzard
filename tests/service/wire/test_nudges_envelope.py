"""An agent node's ``nudges`` decoded from the mock hub through the runner's actual HTTP client."""

import pytest

from tests.support.mock_fleet import http_hub_client, mock_hub, mock_hub_chunk_spec, require_mock_fleet, service_gate
from tests.support.scaffolding import url_of
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.client import ClaimRequest

pytestmark = [pytest.mark.service, service_gate]


def test_the_served_nudges_reach_the_envelope_node() -> None:
    with mock_hub(require_mock_fleet()) as hub, http_hub_client(url_of(hub)) as client:
        spec = mock_hub_chunk_spec("example/issues/1")
        spec["nodes"]["build"]["nudges"] = 2
        seeded = hub.post("/_seed/chunk", json=spec)
        assert seeded.status_code == 201, seeded.text
        chunk = seeded.json()["chunk_id"]
        client.register_runner("runner-nudges", "ws", capabilities=(HarnessCapability("claude", default=True),))
        route = client.claim_route(ClaimRequest(chunk, "ws", ["e1"])).claimed
        assert route is not None
        assert route.envelope.node.nudges == 2
