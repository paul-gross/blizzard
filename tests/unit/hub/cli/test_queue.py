"""``blizzard hub queue move`` (unit tier) — a client of the single-chunk fractional
``POST /api/queue/position``, driven here with the client stubbed.
"""

from __future__ import annotations

import httpx2
import pytest

from blizzard.hub.cli import hub as hub_group
from tests.support.worker_http import Bound, bind_stubs


class _FakeResponse:
    def __init__(self, status_code: int, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://hub.test")
            raise httpx2.HTTPStatusError(
                "error", request=request, response=httpx2.Response(self.status_code, request=request)
            )


def _queue_response(chunk_ids: list[str]) -> _FakeResponse:
    entries = [{"chunk_id": cid, "graph_id": "gr_1", "position": i} for i, cid in enumerate(chunk_ids)]
    return _FakeResponse(200, {"entries": entries})


def _stub(peek_order: list[str]) -> tuple[Bound, list[tuple[str, object]]]:
    calls: list[tuple[str, object]] = []

    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        calls.append((url, None))
        return _queue_response(peek_order)

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _queue_response(peek_order)

    return bind_stubs(get=fake_get, post=fake_post), calls


def test_queue_move_to_front_sends_null_after_chunk_id() -> None:
    bound, calls = _stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(
        hub_group,
        ["queue", "move", "ch_c", "0"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("http://hub.local:8421/api/queue", None),
        ("http://hub.local:8421/api/queue/position", {"chunk_id": "ch_c", "after_chunk_id": None}),
    ]


def _queue_page_response(chunk_ids: list[str], *, next_cursor: str | None) -> _FakeResponse:
    entries = [{"chunk_id": cid, "graph_id": "gr_1", "position": i} for i, cid in enumerate(chunk_ids)]
    return _FakeResponse(200, {"entries": entries, "next_cursor": next_cursor})


def _stub_two_pages(
    first_page: list[str], second_page: list[str], *, cursor: str = "cur_2"
) -> tuple[Bound, list[tuple[str, dict[str, str]]]]:
    """``GET /api/queue`` split across two pages, ``fake_get`` branching on the drain's
    own ``cursor`` param — proves the CLI's paging loop, not a canned whole-order response."""
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_get(url: str, *, timeout: float, params: dict[str, str] | None = None) -> _FakeResponse:
        assert params is not None
        # `cli.get_all` mutates and reuses one `params` dict across pages — capture a
        # copy per call, or every recorded call would end up sharing its final state.
        calls.append((url, dict(params)))
        if params.get("cursor") == cursor:
            return _queue_page_response(second_page, next_cursor=None)
        return _queue_page_response(first_page, next_cursor=cursor)

    def fake_post(url: str, *, json: dict[str, str], timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _queue_page_response(first_page + second_page, next_cursor=None)

    return bind_stubs(get=fake_get, post=fake_post), calls


def test_queue_move_drains_a_multi_page_ready_order_before_anchoring() -> None:
    # ch_d only exists on the second page — an index that only makes sense once both
    # pages are combined proves `queue move` doesn't silently truncate to the first one.
    bound, calls = _stub_two_pages(["ch_a", "ch_b"], ["ch_c", "ch_d"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_a", "3"])

    assert result.exit_code == 0, result.output
    get_calls = [call for call in calls if call[0].endswith("/api/queue")]
    assert len(get_calls) == 2
    assert get_calls[0][1].get("cursor") is None
    assert get_calls[1][1].get("cursor") == "cur_2"
    assert calls[-1] == (
        "http://127.0.0.1:8421/api/queue/position",
        {"chunk_id": "ch_a", "after_chunk_id": "ch_d"},
    )


def test_queue_move_to_the_middle_sends_the_preceding_chunk_as_after_chunk_id() -> None:
    bound, calls = _stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_c", "1"])

    assert result.exit_code == 0, result.output
    assert calls[-1] == ("http://127.0.0.1:8421/api/queue/position", {"chunk_id": "ch_c", "after_chunk_id": "ch_a"})


def test_queue_move_past_the_end_clamps_and_anchors_after_the_last_remaining_chunk() -> None:
    bound, calls = _stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_a", "99"])

    assert result.exit_code == 0, result.output
    assert calls[-1] == ("http://127.0.0.1:8421/api/queue/position", {"chunk_id": "ch_a", "after_chunk_id": "ch_c"})


def test_queue_move_reports_409_when_chunk_is_not_ready() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _queue_response(["ch_a", "ch_b"])

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "chunk ch_a is not in the ready list (it is not_ready)"})

    bound = bind_stubs(get=fake_get, post=fake_post)

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_a", "0"])

    assert result.exit_code != 0
    assert "not in the ready list" in result.output


def test_queue_move_reports_the_failed_operation_when_the_body_names_no_detail() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _queue_response(["ch_a", "ch_b"])

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {})

    bound = bind_stubs(get=fake_get, post=fake_post)

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_a", "0"])

    assert result.exit_code != 0
    assert "POST /queue/position failed:" in result.output


def test_queue_set_reports_409_when_a_named_chunk_is_not_ready() -> None:
    def fake_put(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "chunk ch_a is not in the ready list (it is not_ready)"})

    bound = bind_stubs(put=fake_put)

    result = bound.runner.invoke(hub_group, ["queue", "set", "ch_a"])

    assert result.exit_code != 0
    assert "not in the ready list" in result.output


def test_queue_set_reports_the_failed_operation_when_the_body_names_no_detail() -> None:
    def fake_put(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {})

    bound = bind_stubs(put=fake_put)

    result = bound.runner.invoke(hub_group, ["queue", "set", "ch_a"])

    assert result.exit_code != 0
    assert "PUT /queue failed:" in result.output


def test_queue_show_marks_a_blocked_entry() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "entries": [
                    {
                        "chunk_id": "ch_1",
                        "graph_id": "gr_1",
                        "position": 0,
                        "blocked": {"prerequisite_chunk_id": "ch_prereq"},
                    },
                    {"chunk_id": "ch_2", "graph_id": "gr_1", "position": 1},
                ]
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["queue", "get"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "[blocked on ch_prereq]" in lines[0]
    assert "[blocked" not in lines[1]


def test_queue_move_echoes_where_the_hub_landed_the_chunk_not_the_argument() -> None:
    bound, _ = _stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_a", "99"])

    assert result.exit_code == 0, result.output
    assert "moved ch_a to position 0" in result.output


def test_queue_show_renders_each_entrys_urgency_and_dashes_one_naming_none() -> None:
    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        return _FakeResponse(
            200,
            {
                "entries": [
                    {
                        "chunk_id": "ch_1",
                        "graph_id": "gr_1",
                        "position": 0,
                        "urgency": {"urgency_id": "urg_1", "slug": "urgent"},
                    },
                    {"chunk_id": "ch_2", "graph_id": "gr_1", "position": 1},
                ]
            },
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(hub_group, ["queue", "get"])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "0  ch_1  urgency=urgent  graph=gr_1"
    assert lines[1] == "1  ch_2  urgency=-  graph=gr_1"


def _placement_stub(order: list[str], answer: _FakeResponse | None = None) -> tuple[Bound, list[tuple[str, object]]]:
    calls: list[tuple[str, object]] = []

    def fake_get(url: str, *, timeout: float, params: object | None = None) -> _FakeResponse:
        calls.append((url, None))
        return _queue_response(order)

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return answer or _queue_response(order)

    return bind_stubs(get=fake_get, post=fake_post), calls


_PLACEMENT_URL = "http://127.0.0.1:8421/api/queue/placement"


@pytest.mark.parametrize(
    ("args", "placement"),
    [
        (["--front"], {"kind": "front"}),
        (["--after", "ch_a"], {"kind": "after", "anchor_chunk_id": "ch_a"}),
        (["--before", "ch_c"], {"kind": "before", "anchor_chunk_id": "ch_c"}),
        (["--between", "ch_a", "ch_c"], {"kind": "between", "after_chunk_id": "ch_a", "before_chunk_id": "ch_c"}),
        (["--gap", "ch_a", "ch_c"], {"kind": "gap", "after_chunk_id": "ch_a", "before_chunk_id": "ch_c"}),
        (["--gap", "-", "ch_a"], {"kind": "gap", "after_chunk_id": None, "before_chunk_id": "ch_a"}),
        (["--gap", "ch_c", "-"], {"kind": "gap", "after_chunk_id": "ch_c", "before_chunk_id": None}),
    ],
)
def test_queue_move_posts_each_option_form_as_its_placement_and_reads_no_list(
    args: list[str], placement: dict[str, object]
) -> None:
    bound, calls = _placement_stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_b", *args])

    assert result.exit_code == 0, result.output
    assert calls == [(_PLACEMENT_URL, {"chunk_id": "ch_b", "placement": placement})]


@pytest.mark.parametrize(
    "args",
    [[], ["--front", "--after", "ch_a"], ["0", "--front"], ["--between", "ch_a", "ch_c", "--gap", "-", "-"]],
)
def test_queue_move_refuses_no_form_or_several_before_any_request(args: list[str]) -> None:
    bound, calls = _placement_stub(["ch_a", "ch_b"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_b", *args])

    assert result.exit_code == 2
    assert "Name exactly one of POSITION, --front, --after, --before, --between or --gap." in result.output
    assert calls == []


@pytest.mark.parametrize(
    ("order", "line"),
    [
        (["ch_a", "ch_b", "ch_c"], "moved ch_b to position 1 (after ch_a, before ch_c)"),
        (["ch_b", "ch_a"], "moved ch_b to position 0 (at the front, before ch_a)"),
        (["ch_a", "ch_b"], "moved ch_b to position 1 (after ch_a, at the end)"),
    ],
)
def test_queue_move_names_the_landed_whole_list_position_and_neighbours(order: list[str], line: str) -> None:
    bound, _ = _placement_stub(order)

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_b", "--after", "ch_a"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [line]


def test_queue_move_reports_a_placement_refusal_in_the_hubs_words_once() -> None:
    refusal = _FakeResponse(
        409,
        {
            "type": "urn:blizzard:problem:placement-gap-not-adjacent",
            "title": "Placement gap not adjacent",
            "status": 409,
            "detail": "ch_a and ch_c are no longer neighbours in the ready list",
        },
    )
    bound, calls = _placement_stub(["ch_a", "ch_b", "ch_c"], refusal)

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_b", "--gap", "ch_a", "ch_c"])

    assert result.exit_code == 1
    assert "ch_a and ch_c are no longer neighbours in the ready list" in result.output
    assert len(calls) == 1


def test_queue_move_reports_an_older_hubs_untyped_405_as_an_unsupported_placement_without_a_second_request() -> None:
    bound, calls = _placement_stub(["ch_a", "ch_b"], _FakeResponse(405, {"detail": "Method Not Allowed"}))

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_b", "--front"])

    assert result.exit_code == 1
    assert (
        "Method Not Allowed (POST /queue/placement: the placement options need a hub that serves it)" in result.output
    )
    assert calls == [(_PLACEMENT_URL, {"chunk_id": "ch_b", "placement": {"kind": "front"}})]


def test_queue_move_numeric_position_warns_deprecated_and_moves_as_before() -> None:
    bound, calls = _placement_stub(["ch_a", "ch_b", "ch_c"])

    result = bound.runner.invoke(hub_group, ["queue", "move", "ch_c", "1"])

    assert result.exit_code == 0, result.output
    assert "deprecated" in result.output
    assert "--front, --after, --before, --between or --gap" in result.output
    assert calls[-1] == ("http://127.0.0.1:8421/api/queue/position", {"chunk_id": "ch_c", "after_chunk_id": "ch_a"})
    assert "moved ch_c to position 2" in result.output
