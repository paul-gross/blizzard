"""Graph and node marks over the API (component tier): minted, read back, listed, and their icons served."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import HubHarness, build_hub, capture_statements, count_rows_read

_PNG = b"\x89PNG\r\n\x1a\n"
_DIGEST = hashlib.sha256(_PNG).hexdigest()
_ICON = {"media_type": "image/png", "data": base64.b64encode(_PNG).decode()}


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    return build_hub(tmp_path)


def _definition(name: str, *, graph: dict[str, object] | None = None, node: dict[str, object] | None = None) -> str:
    choices = {"pass": {"description": "ok", "to": "done"}}
    build = {"executor": "runner", "prompt": "work", "judgement": {"prompt": "judge", "choices": choices}}
    doc = {"name": name, "entry": "build", **(graph or {}), "nodes": {"build": {**build, **(node or {})}}}
    return json.dumps(doc, ensure_ascii=False)


def _mint(hub: HubHarness, definition: str) -> dict[str, Any]:
    minted = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert minted.status_code == 201, minted.text
    return minted.json()


def test_a_marked_definition_mints_and_every_read_carries_its_marks(hub: HubHarness) -> None:
    minted = _mint(hub, _definition("marked", graph={"emoji": "🚀"}, node={"icon": _ICON}))
    graph_id = minted["graph_id"]

    shown = hub.client.get(f"/api/graphs/{graph_id}").json()
    graph_mark, node_mark = {"emoji": "🚀", "icon_digest": None}, {"emoji": None, "icon_digest": _DIGEST}
    for view in (minted, shown):
        assert view["mark"] == graph_mark
        assert view["nodes"][0]["mark"] == node_mark
    assert [g["mark"] for g in hub.client.get("/api/graphs").json()] == [graph_mark]
    assert hub.client.get("/api/marks/graphs").json() == {
        "ends": [],
        "graphs": [{"graph_id": graph_id, "mark": graph_mark}],
        "nodes": [{"node_id": shown["nodes"][0]["node_id"], "mark": node_mark}],
    }
    assert _mint(hub, shown["definition_yaml"])["nodes"][0]["mark"] == node_mark


def test_the_marks_read_reaches_retired_mints_and_only_marked_rows(hub: HubHarness) -> None:
    marked = _mint(hub, _definition("marked", graph={"icon": _ICON}))
    hub.client.post(f"/api/graphs/{marked['graph_id']}/retire")

    def rows() -> int:
        return count_rows_read(hub.engine, lambda: hub.client.get("/api/marks/graphs"))

    before = rows()
    for index in range(3):
        assert _mint(hub, _definition(f"plain-{index}"))["mark"] is None

    assert rows() == before
    listed = hub.client.get("/api/marks/graphs").json()
    assert [g["graph_id"] for g in listed["graphs"]] == [marked["graph_id"]]
    assert listed["nodes"] == []


@pytest.mark.parametrize(
    ("mark", "reason"),
    [
        ({"icon": {**_ICON, "media_type": "image/svg+xml"}}, "SVG is refused"),
        ({"icon": {**_ICON, "data": base64.b64encode(_PNG + bytes(32 * 1024)).decode()}}, "at most 32768 bytes"),
        ({"emoji": "🚀", "icon": _ICON}, "not both"),
        ({"icon": "./mark.png"}, "was not inlined"),
    ],
)
def test_a_bad_mark_is_a_validation_error_and_mints_nothing(
    hub: HubHarness, mark: dict[str, object], reason: str
) -> None:
    refused = hub.client.post("/api/graphs", json={"definition_yaml": _definition("bad", graph=mark, node=mark)})

    assert refused.status_code == 422, refused.text
    errors = refused.json()["errors"]
    assert [error.split(":")[0] for error in errors] == ["graph", "node `build`"]
    assert all(reason in error for error in errors)
    assert hub.client.get("/api/graphs").json() == []


def test_an_icon_is_served_by_its_digest_and_revalidated_without_reading_it(hub: HubHarness) -> None:
    _mint(hub, _definition("marked", graph={"icon": _ICON}))
    served = hub.client.get(f"/api/marks/icons/{_DIGEST}")
    assert (served.status_code, served.content) == (200, _PNG)
    headers = {
        "etag": f'"{_DIGEST}"',
        "content-security-policy": "default-src 'none'",
        "x-content-type-options": "nosniff",
    }
    assert {**headers, "content-type": "image/png"}.items() <= dict(served.headers).items()

    with capture_statements(hub.engine) as statements:
        again = hub.client.get(f"/api/marks/icons/{_DIGEST}", headers={"If-None-Match": served.headers["etag"]})

    assert (again.status_code, again.content) == (304, b"")
    assert headers.items() <= dict(again.headers).items()
    assert not [sql for sql, _ in statements if "mark_icons.data" in sql]
    unknown = hub.client.get(f"/api/marks/icons/{'0' * 64}")
    assert (unknown.status_code, unknown.json()["type"]) == (404, "urn:blizzard:problem:mark-icon-not-found")


def test_no_listing_or_graph_read_loads_icon_bytes(hub: HubHarness) -> None:
    graph_id = _mint(hub, _definition("marked", graph={"icon": _ICON}, node={"icon": _ICON}))["graph_id"]
    with capture_statements(hub.engine) as statements:
        for path in ("/api/graphs", f"/api/graphs/{graph_id}", "/api/marks/graphs"):
            assert hub.client.get(path).status_code == 200
    assert statements
    assert not [sql for sql, _ in statements if "mark_icons" in sql]


def test_end_marks_follow_the_mint_and_serve_their_icons(hub: HubHarness) -> None:
    ends = {"done": {"icon": _ICON}, "stopped": {"emoji": "🛑"}}
    first = _mint(hub, _definition("release", graph={"ends": ends}))
    second = _mint(hub, _definition("release", graph={"ends": {"done": {"emoji": "✅"}}}))
    plain = _mint(hub, _definition("plain"))
    expected = {"done": {"emoji": None, "icon_digest": _DIGEST}, "stopped": {"emoji": "🛑", "icon_digest": None}}
    assert first["ends"] == expected
    assert second["ends"] == {"done": {"emoji": "✅", "icon_digest": None}}
    assert plain["ends"] == {}
    listed = {g["graph_id"]: g["ends"] for g in hub.client.get("/api/graphs").json()}
    for graph in (first, second, plain):
        key = graph["graph_id"]
        assert hub.client.get(f"/api/graphs/{key}").json()["ends"] == listed[key] == graph["ends"]
    index = hub.client.get("/api/marks/graphs").json()["ends"]
    assert {(item["graph_id"], item["end"]): item["mark"] for item in index} == {
        (graph["graph_id"], end): mark for graph in (first, second) for end, mark in graph["ends"].items()
    }
    assert hub.client.get(f"/api/marks/icons/{_DIGEST}").content == _PNG


def test_end_errors_are_reported_alongside_node_errors(hub: HubHarness) -> None:
    ends = {"done": {"emoji": "bad"}, "stopped": {"icon": _ICON, "emoji": "🛑"}, "escalate": {"emoji": "🚀"}}
    definition = _definition("bad", graph={"ends": ends}, node={"icon": "bad.png"})
    refused = hub.client.post("/api/graphs", json={"definition_yaml": definition})
    assert refused.status_code == 422
    assert {error.split(":")[0] for error in refused.json()["errors"]} == {
        "end `done`",
        "end `stopped`",
        "end `escalate`",
        "node `build`",
    }
