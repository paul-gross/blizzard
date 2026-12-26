"""Graph API, stored node and envelope agree about the interpretation of checks."""

from datetime import UTC, datetime
from pathlib import Path

from tests.support.config_inputs import HUB_FLAGS
from tests.support.scaffolding import build_hub
from winter_fleet.hub.api.node_steps import node_envelope
from winter_fleet.hub.cli.graph import GraphDetail
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.execution.envelope import Envelope
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.runner.hub.node_steps import envelope_of
from winter_fleet.wire.envelope import NodeEnvelope
from winter_fleet.wire.graph import GraphView

_YAML = """
name: verify-only
entry: verify
nodes:
  verify:
    mode: shell
    checks: []
    judgement:
      choices:
        pass: {description: green, to: done}
        fail: {description: red, to: escalate}
"""


def test_shell_graph_needs_no_runner_and_delivers_no_session_or_prompt(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    response = hub.client.post("/api/graphs", json={"definition_yaml": _YAML})
    assert response.status_code == 201, response.text
    graph_id = response.json()["graph_id"]
    view = hub.client.get(f"/api/graphs/{graph_id}").json()
    assert view["definition_yaml"] == _YAML
    node = view["nodes"][0]
    assert node["mode"] == "shell" and node["checks"] == []
    assert node["produces"] == [{"name": "check-report", "kind": "asset"}]
    assert {choice["name"] for choice in node["choices"]} == {"pass", "fail"}
    detail = "\n".join(GraphDetail(GraphView.model_validate(view)).lines())
    assert "mode=shell  checks=[]" in detail and "[pass]--> done" in detail and "[fail]--> escalate" in detail
    graph = hub.default_adapter(IReadGraphRepository).get(graph_id)
    assert graph is not None
    chunk = Chunk(
        chunk_id="ch_test",
        graph_id=graph_id,
        minted_at=datetime(2026, 12, 12, tzinfo=UTC),
        work_refs=[],
        default_model=["unused"],
        default_effort="high",
        default_harnesses=["unused"],
    )
    wire = node_envelope(Envelope(chunk, graph, graph.nodes[0], [], 1, entered_by_restart=True), HUB_FLAGS)
    decoded = envelope_of(NodeEnvelope.model_validate_json(wire.model_dump_json()))
    assert decoded.node.mode == "shell" and decoded.node.checks == []
    assert decoded.prompt is decoded.judgement_prompt is None
    assert decoded.node.session_model == decoded.node.session_harnesses == []
    assert decoded.node.session_effort is decoded.node.session_name is None
    assert decoded.node.session == "resume"


def test_stored_shell_graph_preserves_check_names_and_limits_in_authored_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    source = _YAML.replace("checks: []", "checks: [{slug: test, timeout: 15}, build, test]")
    response = hub.client.post("/api/graphs", json={"definition_yaml": source})
    assert response.status_code == 201, response.text
    graph_id = response.json()["graph_id"]
    node = hub.client.get(f"/api/graphs/{graph_id}").json()["nodes"][0]
    assert node["checks"] == ["test", "build", "test"]
    assert node["check_specs"] == [
        {"slug": "test", "timeout": 15},
        {"slug": "build", "timeout": 1800},
        {"slug": "test", "timeout": 1800},
    ]


def test_legacy_inline_commands_and_gates_round_trip(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    source = (
        _YAML.replace("    mode: shell\n", "")
        .replace("checks: []", "checks: [make test]\n    checks_cwd: web\n    checks_timeout: 15")
        .replace("judgement:", "judgement:\n      prompt: Judge")
        .replace("to: done", "to: done, requires_checks: true")
    )
    response = hub.client.post("/api/graphs", json={"definition_yaml": source})
    assert response.status_code == 201, response.text
    graph_id = response.json()["graph_id"]
    view = hub.client.get(f"/api/graphs/{graph_id}").json()
    assert view["definition_yaml"] == source
    node = view["nodes"][0]
    assert node["mode"] == "agent" and node["checks"] == ["make test"]
    assert node["check_specs"] == []
    assert (node["checks_cwd"], node["checks_timeout"]) == ("web", 15)
    assert next(c for c in node["choices"] if c["name"] == "pass")["requires_checks"]
    legacy = NodeEnvelope.model_validate(
        {
            "chunk_id": "ch_test",
            "graph_id": graph_id,
            "epoch": 1,
            "prompt": None,
            "judgement_prompt": "Judge",
            "node": {**node, "node_name": node["name"]},
        }
    )
    old_body = legacy.model_dump(exclude={"node": {"mode"}})
    assert envelope_of(NodeEnvelope.model_validate(old_body)).node.mode == "agent"
