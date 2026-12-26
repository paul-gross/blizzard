"""The mock hub's ``acts_on_hub`` on the envelope a runner claims, read as the wire model a runner parses."""

import pytest

from tests.support.mock_fleet import mock_hub, mock_hub_chunk_spec, require_mock_fleet, service_gate
from tests.support.runner_join import add_runner
from winter_fleet.wire.envelope import NodeEnvelope

pytestmark = [pytest.mark.service, service_gate]


@pytest.mark.parametrize("acts", [True, False])
def test_the_served_value_parses_as_the_real_wire_field(acts: bool) -> None:
    with mock_hub(require_mock_fleet()) as hub:
        spec = mock_hub_chunk_spec("example/issues/1")
        spec["nodes"]["build"]["acts_on_hub"] = acts
        seeded = hub.post("/_seed/chunk", json=spec)
        assert seeded.status_code == 201, seeded.text
        _, token = add_runner(hub, "runner-acts")
        path = f"/api/fleet/chunks/{seeded.json()['chunk_id']}/envelope"
        served = hub.get(path, headers={"Authorization": f"Bearer {token}"})
        assert served.status_code == 200, served.text
        assert served.json()["node"]["acts_on_hub"] is acts
        assert NodeEnvelope.model_validate(served.json()).node.acts_on_hub is acts
