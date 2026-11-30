"""The derive-once read sweep (component tier): a single-chunk write verb's
domain gate reuses `ChunkChanged.before`'s own facts load instead of reloading them, and
`answer_question` reads the question and its chunk's facts once on the route and once under
the chunk lock, never again to find the winner's chunk; a completion loads its facts, record
and graphs once on each side of its write.
Identity resolves through one `Depends(require(...))` now, not a second manual resolve."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from blizzard.auth_core import Role
from blizzard.foundation.clock import IClock
from blizzard.hub.api.chunk_frames import ChunkFrameLoader
from blizzard.hub.api.chunk_views import ChunkViewAssembler
from blizzard.hub.auth.internal.session_repository import SessionRepository
from blizzard.hub.domain.chunk.model import ChunkFacts
from blizzard.hub.domain.kernel.transactions import Transaction
from blizzard.hub.store.internal.chunk_decisions_store import ChunkDecisionsStore
from blizzard.hub.store.internal.chunk_facts_store import ChunkFactsStore
from blizzard.hub.store.internal.chunk_questions_store import ChunkQuestionsStore
from blizzard.hub.store.internal.chunk_record_store import ChunkRecordStore
from blizzard.hub.store.internal.graph_store import GraphStore
from blizzard.hub.store.scoped import ScopedConnections
from tests.support.chunk_questions import ask_question
from tests.support.gate_decisions import GATE_YAML
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    hub_store_connections,
    ingest,
    rebuilt_default_service,
    report_lease,
    resolve_default_tenant_with,
    seed_session,
    seed_user,
)


class _CountingFactsStore(ChunkFactsStore):
    """Counts ``load_facts`` per chunk id — the seam a write verb's route
    (``ChunkChanged.before``/``publish``) and its domain gate both reach through."""

    def __init__(self, store: ScopedConnections, clock: IClock) -> None:
        super().__init__(store, clock)
        self.load_facts_calls: dict[str, int] = {}

    def load_facts(self, chunk_id: str, *, transaction: Transaction | None = None) -> ChunkFacts | None:
        self.load_facts_calls[chunk_id] = self.load_facts_calls.get(chunk_id, 0) + 1
        return super().load_facts(chunk_id, transaction=transaction)


def _wire_counting_facts(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> _CountingFactsStore:
    counting = _CountingFactsStore(hub_store_connections(hub.engine), hub.clock)
    resolve_default_tenant_with(
        hub,
        monkeypatch,
        {
            ChunkViewAssembler: rebuilt_default_service(hub, ChunkViewAssembler, facts=counting),
            ChunkFrameLoader: replace(hub.default_adapter(ChunkFrameLoader), facts=counting),
        },
    )
    return counting


def _record_calls(monkeypatch: pytest.MonkeyPatch, store_type: type, method: str) -> list[tuple[str, Any]]:
    """Record ``(first argument, transaction)`` for every call to ``store_type.method`` on any
    instance — the route's repositories and the ones composition hands the domain services
    alike, so a service's own re-read is counted beside the route's."""
    original = getattr(store_type, method)
    calls: list[tuple[str, Any]] = []

    def recording(self: Any, key: str, *args: Any, **kwargs: Any) -> Any:
        calls.append((key, kwargs.get("transaction")))
        return original(self, key, *args, **kwargs)

    monkeypatch.setattr(store_type, method, recording)
    return calls


@dataclass
class _CountingSessions:
    """Counts ``get_by_hash`` on the hub's session repository — the identity-resolution seam a
    session-gated route reaches through the process container."""

    calls: list[tuple[str, Any]]

    @property
    def get_by_hash_calls(self) -> int:
        return len(self.calls)


def _wire_counting_sessions(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> _CountingSessions:
    return _CountingSessions(_record_calls(monkeypatch, type(hub.resolve_hub(SessionRepository)), "get_by_hash"))


# --- facts-load counting: pause, stop, question-answer -----------------------------


def test_pause_calls_load_facts_exactly_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: 4 (``ChunkChanged.before``, ``PauseService``'s own reload, ``publish``,
    ``ChunkViewAssembler.view``'s reload). After: 2 — pre-write and post-write only."""
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.post(f"/api/chunks/{chunk_id}/pause", json={"by": "alice"})

    assert resp.status_code == 202, resp.text
    assert counting.load_facts_calls[chunk_id] == 2


def test_stop_calls_load_facts_exactly_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: 4 (``ChunkChanged.before``, ``StopService``'s own reload, ``publish``,
    ``ChunkViewAssembler.view``'s reload). After: 2 — pre-write and post-write only."""
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    counting = _wire_counting_facts(hub, monkeypatch)

    resp = hub.client.post(f"/api/chunks/{chunk_id}/stop", json={"by": "alice"})

    assert resp.status_code == 202, resp.text
    assert counting.load_facts_calls[chunk_id] == 2


def test_answer_question_loads_facts_twice_on_the_route_and_once_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3 per request: pre-write via ``ChunkChanged.before`` and post-write via ``publish``,
    each a scoped read, with ``QuestionService.answer``'s re-read under the chunk lock between
    them — the read its decision rests on."""
    hub = build_hub(tmp_path)
    chunk_id = ask_question(hub)
    calls = _record_calls(monkeypatch, ChunkFactsStore, "load_facts")

    resp = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})

    assert resp.status_code == 201, resp.text
    assert [transaction is not None for key, transaction in calls if key == chunk_id] == [False, True, False]


def test_answer_question_reads_the_question_once_on_the_route_and_once_under_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2 per request: the route's pre-answer read, which names the chunk to lock, and
    ``QuestionService.answer``'s re-read under that lock. The winner is never re-read to find
    its ``chunk_id`` — the pre-answer read already names it."""
    hub = build_hub(tmp_path)
    ask_question(hub)
    calls = _record_calls(monkeypatch, ChunkQuestionsStore, "get_question")

    resp = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"})

    assert resp.status_code == 201, resp.text
    assert [(key, transaction is not None) for key, transaction in calls] == [("qn_1", False), ("qn_1", True)]


# --- the completion route: one load of each value on each side of the write ---------

_COMPLETION_FLOW_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: On to review.
          to: review
  review:
    executor: runner
    prompt: Review.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Done.
          to: done
"""


@dataclass
class _CompletionReads:
    """The repository calls one completion request made, from its first to its last."""

    facts: list[tuple[str, Any]]
    records: list[tuple[str, Any]]
    gates: list[tuple[str, Any]]
    graphs: list[tuple[str, Any]]
    named_graphs: list[tuple[str, Any]]
    graph_batches: list[tuple[Any, Any]]

    def unlocked_facts_around_the_write(self) -> tuple[int, int]:
        """The untransacted facts loads before the first transacted one, and after the last."""
        transacted = [transaction is not None for _key, transaction in self.facts]
        first = transacted.index(True)
        last = len(transacted) - 1 - transacted[::-1].index(True)
        return transacted[:first].count(False), transacted[last + 1 :].count(False)


def _completing(hub: HubHarness, monkeypatch: pytest.MonkeyPatch, *, mint_newer: bool) -> tuple[str, _CompletionReads]:
    """Claim a chunk, complete its first node with ``pass``, and report the outcome and the reads."""
    definition = {"definition_yaml": _COMPLETION_FLOW_YAML}
    assert hub.client.post("/api/graphs", json=definition).status_code == 201
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    report_lease(hub, chunk_id, epoch=1, seq=1)
    if mint_newer:
        hub.clock.advance(timedelta(seconds=1))
        assert hub.client.post("/api/graphs", json=definition).status_code == 201
    reads = _CompletionReads(
        facts=_record_calls(monkeypatch, ChunkFactsStore, "load_facts"),
        records=_record_calls(monkeypatch, ChunkRecordStore, "get"),
        gates=_record_calls(monkeypatch, ChunkDecisionsStore, "decision_for_chunk"),
        graphs=_record_calls(monkeypatch, GraphStore, "get"),
        named_graphs=_record_calls(monkeypatch, GraphStore, "get_enabled_by_name"),
        graph_batches=_record_calls(monkeypatch, GraphStore, "get_many"),
    )

    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={
            "choice": "pass",
            "epoch": 1,
            "runner_id": "r1",
            "from_node_id": claim.json()["envelope"]["node"]["node_id"],
            "artifacts": [],
        },
    )

    assert resp.status_code == 200, resp.text
    return resp.json()["outcome"], reads


def test_a_transition_completion_loads_each_value_once_on_each_side_of_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, reads = _completing(build_hub(tmp_path), monkeypatch, mint_newer=False)

    assert outcome == "next"
    assert reads.unlocked_facts_around_the_write() == (1, 1)
    assert [transaction for _key, transaction in reads.facts].count(None) == 2
    assert len(reads.records) == 1
    assert reads.gates == []
    loaded = [graph_id for graph_id, _transaction in reads.graphs]
    assert len(loaded) == len(set(loaded)) == 1
    assert (reads.named_graphs, reads.graph_batches) == ([], [])


def test_a_migrating_completion_loads_no_graph_twice_and_re_reads_the_record_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, reads = _completing(build_hub(tmp_path, follow_latest=True), monkeypatch, mint_newer=True)

    assert outcome == "migrated"
    assert reads.unlocked_facts_around_the_write() == (1, 1)
    assert [transaction for _key, transaction in reads.records] == [None, None]
    # The pin, then the newer mint it follows to — which is also the post-write pin.
    loaded = [graph_id for graph_id, _transaction in reads.graphs]
    assert len(loaded) == len(set(loaded)) == 2
    assert (reads.named_graphs, reads.graph_batches) == ([], [])


# --- identity resolves once per request, under auth.mode = "oauth" -----------------


def _superuser_cookie(hub: HubHarness) -> dict[str, str]:
    user = seed_user(hub, username="root", role=Role.SUPERUSER)
    token = seed_session(hub, user)
    return {"Cookie": f"bz_session={token}"}


def test_answer_question_resolves_the_session_exactly_once_under_oauth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before: 2 (``require(QUESTION_ANSWER)``'s own resolve, plus ``resolved_username``'s
    separate manual resolve). After: 1 — a single ``Depends(require(...))`` parameter."""
    hub = build_hub(tmp_path, auth_mode="oauth")
    cookie = _superuser_cookie(hub)
    graph = hub.client.post("/api/graphs", json={"definition_yaml": GATE_YAML}, headers=cookie)
    assert graph.status_code == 201, graph.text
    chunk_id = hub.client.post("/api/chunks", json={"tokens": ["default:1"]}, headers=cookie).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote", headers=cookie).status_code == 202
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    asked = hub.client.post(
        "/api/questions",
        json={
            "question_id": "qn_1",
            "chunk_id": chunk_id,
            "node_id": "nd_build",
            "session_id": "sess-1",
            "runner_id": "r1",
            "epoch": 1,
            "question": "Which API?",
            "options": ["rest", "graphql"],
            "asked_at": "2026-07-13T00:00:00+00:00",
        },
        headers=cookie,
    )
    assert asked.status_code == 201, asked.text
    counting = _wire_counting_sessions(hub, monkeypatch)

    resp = hub.client.post("/api/questions/qn_1/answers", json={"answer": "rest"}, headers=cookie)

    assert resp.status_code == 201, resp.text
    assert counting.get_by_hash_calls == 1


def test_resolve_decision_resolves_the_session_exactly_once_under_oauth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before: 2 (``require(GATE_RESOLVE)``'s own resolve, plus ``resolved_username``'s
    separate manual resolve). After: 1 — a single ``Depends(require(...))`` parameter."""
    hub = build_hub(tmp_path, auth_mode="oauth")
    cookie = _superuser_cookie(hub)
    decision_id = _open_decision_under_oauth(hub, cookie)
    counting = _wire_counting_sessions(hub, monkeypatch)

    resp = hub.client.post(f"/api/decisions/{decision_id}/resolutions", json={"choice": "approve"}, headers=cookie)

    assert resp.status_code == 200, resp.text
    assert counting.get_by_hash_calls == 1


def _open_decision_under_oauth(hub: HubHarness, cookie: dict[str, str]) -> str:
    """``_open_decision``'s own setup, cookie-carrying on every session-gated route —
    the claim/lease/completion trio stays bare, since those sit on the runner surface."""
    graph = hub.client.post("/api/graphs", json={"definition_yaml": GATE_YAML}, headers=cookie)
    assert graph.status_code == 201, graph.text
    build_node_id = next(n["node_id"] for n in graph.json()["nodes"] if n["name"] == "build")
    chunk_id = hub.client.post("/api/chunks", json={"tokens": ["default:2"]}, headers=cookie).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote", headers=cookie).status_code == 202
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": "r1", "workspace_id": "w1", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    lease = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "r1",
            "facts": [{"seq": 1, "kind": "lease.minted", "payload": {"chunk_id": chunk_id, "epoch": 1}}],
        },
    )
    assert lease.status_code == 200, lease.text
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": "pass", "epoch": 1, "runner_id": "r1", "from_node_id": build_node_id, "artifacts": []},
    )
    assert resp.json()["outcome"] == "parked_at_gate", resp.text
    decision = hub.client.get(f"/api/chunks/{chunk_id}", headers=cookie).json()["decision"]
    assert decision is not None
    return str(decision["decision_id"])
