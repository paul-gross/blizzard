"""Old and shell envelope fixtures decoded through the runner's actual HTTP client."""

import pytest

from tests.service.wire.shell import seed_shell
from tests.support.mock_fleet import http_hub_client, mock_hub, mock_hub_chunk_spec, require_mock_fleet, service_gate
from tests.support.scaffolding import url_of
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.client import ClaimRequest

pytestmark = [pytest.mark.service, service_gate]


def test_legacy_and_shell_envelopes() -> None:
    with mock_hub(require_mock_fleet()) as hub, http_hub_client(url_of(hub)) as client:
        legacy = hub.post("/_seed/chunk", json=mock_hub_chunk_spec("example/issues/1"))
        assert legacy.status_code == 201, legacy.text
        client.register_runner("runner-parity", "ws", capabilities=(HarnessCapability("claude", default=True),))
        old = client.claim_route(ClaimRequest(legacy.json()["chunk_id"], "ws", ["e1"])).claimed
        assert old is not None and old.envelope.node.mode == "agent"
        assert old.envelope.prompt

        chunk = seed_shell(hub)
        client.register_runner("runner-parity", "ws", shell_checks=True)
        route = client.claim_route(ClaimRequest(chunk, "ws", ["e2"], shell_checks=True)).claimed
        assert route is not None
        envelope = client.get_envelope(chunk)
        assert envelope == route.envelope
        assert envelope.prompt is envelope.judgement_prompt is None
        assert envelope.node.mode == "shell"
        assert envelope.node.checks == ["test", "missing", "build", "test"]
        assert envelope.node.checks_timeout == 42
        assert [(p.name, p.kind) for p in envelope.node.produces] == [("check-report", "asset")]
