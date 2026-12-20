"""Graphs router ``reject_runner_principal`` guard (S5) and mint refusals, component tier.

``src/winter_fleet/hub/api/graphs.py`` was the one operator router still missing
``dependencies=[Depends(reject_runner_principal)]``. This closes that gap: a runner's
bearer token is rejected the same way it is on every other operator verb, while an
anonymous call still succeeds."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.graph_yaml import GRAPH_YAML
from tests.support.scaffolding import build_hub


def test_anonymous_mint_still_succeeds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    resp = hub.client.post("/api/graphs", json={"definition_yaml": GRAPH_YAML})
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("value, shown", [("abc", "'abc'"), ("[1]", "[1]")])
def test_minting_a_non_numeric_retries_max_is_a_422_naming_the_node_and_key(
    tmp_path: Path, value: str, shown: str
) -> None:
    hub = build_hub(tmp_path)
    definition = GRAPH_YAML.replace("max: 1", f"max: {value}")
    resp = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert resp.status_code == 422, resp.text
    assert resp.json()["errors"] == [f"node 'build': `retries.max` must be a whole number, got {shown}"]


def test_runner_bearer_token_is_rejected_on_mint_graph(tmp_path: Path) -> None:
    from tests.support.hub_request_auth import bearer, seed_enrolled

    token = seed_enrolled(tmp_path)
    hub = build_hub(tmp_path)

    resp = hub.client.post("/api/graphs", json={"definition_yaml": GRAPH_YAML}, headers=bearer(token))
    assert resp.status_code == 403


def test_runner_bearer_token_is_rejected_on_list_and_get_graph(tmp_path: Path) -> None:
    from tests.support.hub_request_auth import bearer, seed_enrolled

    token = seed_enrolled(tmp_path)
    warn_hub = build_hub(tmp_path)
    graph_id = warn_hub.client.post("/api/graphs", json={"definition_yaml": GRAPH_YAML}).json()["graph_id"]

    hub = build_hub(tmp_path)
    assert hub.client.get("/api/graphs", headers=bearer(token)).status_code == 403
    assert hub.client.get(f"/api/graphs/{graph_id}", headers=bearer(token)).status_code == 403
