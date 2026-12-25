"""The ``icon:`` file pass of the graph loader (unit tier)."""

from __future__ import annotations

from pathlib import Path

import pytest

from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.graphs import GraphFile, GraphIconFileRefused


def _graph(tmp_path: Path, text: str) -> GraphFile:
    path = tmp_path / "graph.yaml"
    path.write_text(text)
    return GraphFile(path)


def test_an_icon_reference_is_replaced_by_its_files_type_and_bytes(tmp_path: Path) -> None:
    (tmp_path / "graph.png").write_bytes(b"\x01\x02\x03")
    (tmp_path / "node.WEBP").write_bytes(b"\x04\x05\x06")
    graph = _graph(
        tmp_path, "name: g\nicon: graph.png\nnodes:\n  build:\n    icon: ./node.WEBP\n  ship:\n    emoji: 🚀\n"
    )

    assert YAML_CODEC.decode(graph.inlined_yaml(YAML_CODEC).encode()) == {
        "name": "g",
        "icon": {"media_type": "image/png", "data": "AQID"},
        "nodes": {"build": {"icon": {"media_type": "image/webp", "data": "BAUG"}}, "ship": {"emoji": "🚀"}},
    }


def test_end_icons_are_inlined_only_for_known_ends(tmp_path: Path) -> None:
    (tmp_path / "done.png").write_bytes(b"\x01\x02\x03")
    (tmp_path / "stop.webp").write_bytes(b"\x04\x05\x06")
    graph = _graph(
        tmp_path, "ends:\n  done: {icon: ./done.png}\n  stopped: {icon: stop.webp}\n  other: {icon: missing.png}\n"
    )
    assert graph.body["ends"] == {
        "done": {"icon": {"media_type": "image/png", "data": "AQID"}},
        "stopped": {"icon": {"media_type": "image/webp", "data": "BAUG"}},
        "other": {"icon": "missing.png"},
    }


def test_a_missing_end_icon_names_its_end(tmp_path: Path) -> None:
    graph = _graph(tmp_path, "ends:\n  stopped: {icon: gone.png}\n")
    with pytest.raises(GraphIconFileRefused, match="end `stopped`: icon: no file at"):
        _ = graph.body


def test_an_inlined_icon_and_a_key_named_icon_elsewhere_are_left_alone(tmp_path: Path) -> None:
    text = "name: g\nicon: {media_type: image/png, data: AQID}\nnodes:\n  build:\n    with: {icon: a.svg}\n"
    assert _graph(tmp_path, text).body == YAML_CODEC.decode(text.encode())


@pytest.mark.parametrize(
    ("reference", "reason"),
    [("gone.png", "node `build`: icon: no file at"), ("mark.svg", "an icon is a .png or .webp file")],
)
def test_an_icon_file_that_is_missing_or_no_icon_is_refused(tmp_path: Path, reference: str, reason: str) -> None:
    graph = _graph(tmp_path, f"name: g\nnodes:\n  build:\n    icon: {reference}\n")
    with pytest.raises(GraphIconFileRefused, match=reason):
        _ = graph.body
