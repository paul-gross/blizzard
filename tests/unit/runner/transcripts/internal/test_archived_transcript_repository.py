"""``HttpArchivedTranscriptRepository`` — driven against a fake hub via ``httpx2.MockTransport``
. The seam's whole contract: every outcome, including a transport failure,
reaches the caller as a value on :class:`ArchivedTranscript`, never a raised exception. Also
pins that the request carries the runner's own auth header — AC3's transport-layer half."""

from __future__ import annotations

from collections.abc import Callable

import httpx2
import pytest

from winter_fleet.runner.transcripts.internal import http_archived_transcript_repository as adapter_module
from winter_fleet.runner.transcripts.internal.http_archived_transcript_repository import (
    HttpArchivedTranscriptRepository,
)
from winter_fleet.wire import auth as auth_wire
from winter_fleet.wire import runner as runner_wire
from winter_fleet.wire import transcript_segment as transcript_segment_wire


def _repo(handler: Callable[[httpx2.Request], httpx2.Response]) -> HttpArchivedTranscriptRepository:
    transport = httpx2.MockTransport(handler)
    client = httpx2.Client(base_url="http://hub.test", transport=transport, headers={"Authorization": "Bearer tok"})
    return HttpArchivedTranscriptRepository(client)


def test_found_turns_are_projected_and_the_request_is_authenticated() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/fleet/chunks/ch_1/transcript-segments"
        assert dict(request.url.params) == {"node_id": "nd_build", "epoch": "1"}
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": True,
                "truncated": False,
                "turns": [
                    {
                        "index": 0,
                        "kind": "asst",
                        "timestamp": None,
                        "text": "hi",
                        "tool": None,
                        "thinking_redacted": False,
                        "sidechain": None,
                        "truncated": False,
                    }
                ],
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)

    assert result.status == "found"
    assert [t.text for t in result.turns] == ["hi"]
    assert result.truncated is False


def test_thinking_kind_redaction_and_nested_sidechain_text_are_projected() -> None:
    """The repository projects a thinking turn and nested sidechain from the response."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": True,
                "truncated": False,
                "turns": [
                    {
                        "index": 0,
                        "kind": "thinking",
                        "timestamp": None,
                        "text": "",
                        "tool": None,
                        "thinking_redacted": True,
                        "sidechain": None,
                        "truncated": False,
                    },
                    {
                        "index": 1,
                        "kind": "tool",
                        "timestamp": None,
                        "text": "",
                        "tool": {
                            "name": "Task",
                            "input": {},
                            "input_unparsed": None,
                            "input_shape": "object",
                            "tool_use_id": "t1",
                            "output": "done",
                            "output_truncated": False,
                        },
                        "thinking_redacted": False,
                        "sidechain": {
                            "agent_id": "agent-1",
                            "agent_type": "explorer",
                            "link": "resolved",
                            "turns": [
                                {
                                    "index": 0,
                                    "kind": "asst",
                                    "timestamp": None,
                                    "text": "nested",
                                    "tool": None,
                                    "thinking_redacted": False,
                                    "sidechain": None,
                                    "truncated": False,
                                }
                            ],
                        },
                        "truncated": False,
                    },
                ],
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)

    assert result.status == "found"
    assert [t.kind for t in result.turns] == ["thinking", "tool"]
    assert result.turns[0].thinking_redacted is True
    sidechain = result.turns[1].sidechain
    assert sidechain is not None
    assert [t.text for t in sidechain.turns] == ["nested"]


def test_empty_turns_is_the_hub_holds_nothing_outcome() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": False,
                "truncated": False,
                "turns": [],
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "empty"
    assert result.turns == []


def test_a_truncated_turn_less_body_reads_as_empty() -> None:
    """The repository reports empty for a turn-less response marked truncated."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": False,
                "truncated": True,
                "turns": [],
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "empty"
    assert result.turns == []


def test_the_recency_cap_keeps_the_newest_turns_and_renumbers_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """An over-cap read keeps the newest turns, reindexes them, and flags truncation."""
    monkeypatch.setattr(adapter_module, "MAX_TURNS", 2)

    def turn(index: int, kind: str, text: str = "") -> dict[str, object]:
        return {
            "index": index,
            "kind": kind,
            "timestamp": None,
            "text": text,
            "tool": None,
            "thinking_redacted": kind == "thinking",
            "sidechain": None,
            "truncated": False,
        }

    def handler(request: httpx2.Request) -> httpx2.Response:
        turns = [
            turn(0, "thinking"),
            turn(1, "asst", "msg-0"),
            turn(2, "thinking"),
            turn(3, "asst", "msg-1"),  # the MAX_TURNS=2 window starts here
            turn(4, "asst", "msg-2"),
        ]
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": True,
                "truncated": False,
                "turns": turns,
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)

    assert [t.text for t in result.turns] == ["msg-1", "msg-2"]
    assert [t.index for t in result.turns] == [0, 1]
    assert result.truncated is True


@pytest.mark.parametrize("status", [401, 403])
def test_401_and_403_are_refused_not_unreachable(status: int) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"detail": "no"})

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "refused"


@pytest.mark.parametrize(
    ("status", "kind", "expected"),
    [
        (401, auth_wire.AUTHENTICATION_REQUIRED, "refused"),
        (401, auth_wire.AUTHENTICATION_REVOKED, "refused"),
        (401, auth_wire.AUTHENTICATION_UNRESOLVED, "refused"),
        (403, transcript_segment_wire.LEASE_OWNERSHIP, "refused"),
        (403, runner_wire.RUNNER_RETIRED, "refused"),
        (401, transcript_segment_wire.LEASE_OWNERSHIP, "unreachable"),
        (403, auth_wire.AUTHENTICATION_REQUIRED, "unreachable"),
        (403, "unknown", "unreachable"),
        (401, None, "unreachable"),
        (403, [], "unreachable"),
    ],
)
def test_typed_refusals_are_classified_by_type_and_status(status: int, kind: object, expected: str) -> None:
    repo = _repo(lambda request: httpx2.Response(status, json={"type": kind, "detail": "no"}))
    assert repo.read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1).status == expected


def test_a_transport_failure_is_unreachable_not_raised() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "unreachable"


def test_a_500_is_unreachable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="boom")

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "unreachable"


def test_a_malformed_body_is_unreachable_not_raised() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"not json")

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)
    assert result.status == "unreachable"


def test_the_max_turns_cap_reindexes_from_zero_and_flags_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter_module, "MAX_TURNS", 2)

    def handler(request: httpx2.Request) -> httpx2.Response:
        turns = [
            {
                "index": i,
                "kind": "asst",
                "timestamp": None,
                "text": f"msg-{i}",
                "tool": None,
                "thinking_redacted": False,
                "sidechain": None,
                "truncated": False,
            }
            for i in range(4)
        ]
        return httpx2.Response(
            200,
            json={
                "chunk_id": "ch_1",
                "node_id": "nd_build",
                "epoch": 1,
                "final": True,
                "truncated": False,
                "turns": turns,
            },
        )

    result = _repo(handler).read_turns(chunk_id="ch_1", node_id="nd_build", epoch=1)

    assert result.truncated is True
    assert [t.text for t in result.turns] == ["msg-2", "msg-3"]
    assert [t.index for t in result.turns] == [0, 1]
