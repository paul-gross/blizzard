"""Mint the operator example and follow both outcomes to their report readers."""

from pathlib import Path

from tests.support.scaffolding import build_hub


def test_verify_and_repair_example(tmp_path: Path) -> None:
    example = Path(__file__).parents[2] / "docs" / "verify-and-repair.yaml"
    hub = build_hub(tmp_path)
    minted = hub.client.post("/api/graphs", json={"definition_yaml": example.read_text()})
    assert minted.status_code == 201, minted.text
    graph = minted.json()
    nodes = {node["name"]: node for node in graph["nodes"]}
    verify = nodes["verify"]
    assert graph["entry_node_id"] == verify["node_id"]
    assert verify["mode"] == "shell"
    assert verify["checks"] == ["test"]
    assert [(item["name"], item["kind"]) for item in verify["produces"]] == [("check-report", "asset")]

    destinations = {edge["choice_id"]: edge["to_node_name"] for edge in graph["edges"]}
    routes = {
        (name, choice["name"]): destinations[choice["choice_id"]]
        for name, node in nodes.items()
        for choice in node["choices"]
    }
    assert routes["verify", "pass"] == "review"
    assert routes["verify", "fail"] == "repair"
    assert routes["repair", "ready"] == "verify"
    assert routes["review", "accepted"] == "done"
    for outcome in ("pass", "fail"):
        reader = nodes[routes["verify", outcome]]
        assert "blizzard runner artifact get check-report --node verify --content" in reader["prompt"]
