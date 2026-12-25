"""``POST /api/fleet/events``' broadcast side batched across a landed fact batch's
distinct chunks (component tier) — ``IngestBroadcast.before_ingest``/``publish`` each read
every touched chunk's state once through :class:`~winter_fleet.hub.api.chunk_events.ChunkChanged`'s
and :class:`~winter_fleet.hub.api.chunk_events.ChunkFrameState`'s plural constructors, rather
than once per fact. Also pins that the frames this path emits are unchanged, and that the
non-batch, single-chunk ``ChunkChanged`` call sites keep their own statement counts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.support.scaffolding import HubHarness, build_hub, capture_statements, count_queries, emitted_events, ingest
from winter_fleet.foundation.hub_event_types import HubEventType
from winter_fleet.hub.api.chunk_events import ChunkChanged
from winter_fleet.hub.api.chunk_frames import ChunkFrameLoader
from winter_fleet.hub.api.ingest_broadcast import IngestBroadcast, pushed_facts
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.execution.facts import FactIngestService
from winter_fleet.hub.events.broker import EventBroker
from winter_fleet.wire.facts import EscalationRecordedFact, LeaseMintedFact, RunnerFact, RunnerFactBatch

_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: Build it.
    judgement:
      prompt: Assess the build.
      choices:
        pass:
          description: Complete.
          to: done
"""


def _claim(hub: HubHarness, ref: str, *, runner_id: str) -> str:
    """A promoted, claimed chunk — a live route under its own ``runner_id`` so a batch's
    ``lease.minted``/``escalation.recorded`` facts have somewhere real to land."""
    chunk_id = ingest(hub, [{"source": "default", "ref": ref}])
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": f"w-{runner_id}", "environment_ids": ["e"]},
    )
    assert claim.status_code == 201, claim.text
    return chunk_id


def _seed_scale(hub: HubHarness, m: int) -> list[str]:
    """``m`` distinct chunks, each claimed by the batch's own reporting runner — the only
    runner whose ``lease.minted`` and ``escalation.recorded`` the hub admits for them."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    return [_claim(hub, str(i), runner_id="counter") for i in range(m)]


def _scaled_batch(chunk_ids: list[str]) -> RunnerFactBatch:
    """Two facts per chunk (a lease re-mint and an escalation) — ``k = 2 * len(chunk_ids)``
    facts spread across ``len(chunk_ids)`` distinct chunks, under one fresh runner id
    unrelated to any chunk's own claim (the route-token check runs in ``warn`` mode, so a
    submission from a different runner than the live route's holder is only logged, never
    rejected — this batch's own reporting identity is irrelevant to what it counts)."""
    facts: list[RunnerFact] = []
    seq = 1
    for chunk_id in chunk_ids:
        facts.append(
            LeaseMintedFact.model_validate(
                {"seq": seq, "kind": "lease.minted", "payload": {"chunk_id": chunk_id, "epoch": 2}}
            )
        )
        seq += 1
        facts.append(
            EscalationRecordedFact.model_validate(
                {
                    "seq": seq,
                    "kind": "escalation.recorded",
                    "payload": {"chunk_id": chunk_id, "epoch": 2, "takeover_command": "cd wd && x"},
                }
            )
        )
        seq += 1
    return RunnerFactBatch(facts=facts)


def test_before_ingest_and_publish_query_counts_are_independent_of_batch_size(tmp_path: Path) -> None:
    """``before_ingest`` and ``publish`` each issue the same statement count whether the
    batch touches 2 chunks (4 facts) or 6 (12 facts, 3x) — both well within one
    ``id_batches`` batch, so the counts are exactly equal, not merely bounded."""
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small = build_hub(tmp_path / "small")
    small_ids = _seed_scale(small, 2)
    large = build_hub(tmp_path / "large")
    large_ids = _seed_scale(large, 6)

    batches: dict[str, RunnerFactBatch] = {}
    broadcasts: dict[str, IngestBroadcast] = {}

    def before(hub: HubHarness, ids: list[str], key: str) -> None:
        batch = _scaled_batch(ids)
        batches[key] = batch
        broadcasts[key] = IngestBroadcast.before_ingest(
            hub.default_adapter(ChunkFrameLoader), hub.default_adapter(EventBroker), "counter", batch
        )

    small_before_count = count_queries(small.engine, lambda: before(small, small_ids, "small"))
    large_before_count = count_queries(large.engine, lambda: before(large, large_ids, "large"))
    assert small_before_count == large_before_count

    small_result = small.default_adapter(FactIngestService).ingest("counter", pushed_facts(batches["small"]))
    large_result = large.default_adapter(FactIngestService).ingest("counter", pushed_facts(batches["large"]))
    assert len(small_result.applied) == 4
    assert len(large_result.applied) == 12

    small_publish_count = count_queries(
        small.engine,
        lambda: broadcasts["small"].publish(small_result),
    )
    large_publish_count = count_queries(
        large.engine,
        lambda: broadcasts["large"].publish(large_result),
    )
    assert small_publish_count == large_publish_count


# --- frame equivalence on the ingest arm --------------------------------------------

#: Named "default-delivery" — the packaged default graph's own name (``bzh:`` test
#: convention across this suite) — so a plain ``POST /api/chunks`` minted after this graph
#: binds to it, with no ``graph_name`` field on the chunk-create route to select it by.
#:
#: Two nodes, not one: a migration records a ``chunk_migrations`` fact, never a transition
#: (``bzh:migration-not-transition``), so migrating straight off the entry node would leave
#: ``newest_transition()`` empty and no ``from_graph`` case to exercise. The leading
#: ``assess -> handoff`` transition is what ``prev_node`` resolves against, cross-graph,
#: once ``handoff -> graph:migrate-target`` re-pins the chunk.
_MIGRATE_SRC_YAML = """
name: default-delivery
entry: assess
nodes:
  assess:
    executor: runner
    prompt: Assess.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Hand off.
          to: handoff
  handoff:
    executor: runner
    prompt: Hand off.
    judgement:
      prompt: Assess.
      choices:
        migrate:
          description: Migrate.
          to: graph:migrate-target
"""

_MIGRATE_TARGET_YAML = """
name: migrate-target
entry: handle
nodes:
  handle:
    executor: runner
    prompt: Handle.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Done.
          to: done
"""


def _chunk_changed_frames(hub: HubHarness, *, since: int = 0) -> list[dict[str, Any]]:
    return [json.loads(e["data"]) for e in emitted_events(hub, since=since) if e["event"] == HubEventType.CHUNK_CHANGED]


def _all_frames(hub: HubHarness, *, since: int = 0) -> list[dict[str, Any]]:
    return [{"event": e["event"], **json.loads(e["data"])} for e in emitted_events(hub, since=since)]


def _status_of(hub: HubHarness, chunk_id: str) -> str:
    resp = hub.client.get(f"/api/chunks/{chunk_id}")
    assert resp.status_code == 200, resp.text
    return str(resp.json()["status"])


def test_ingest_batch_frame_sequence_matches_per_fact_publish(tmp_path: Path) -> None:
    """An interleaved batch across three chunks — a lease re-mint, an escalation, a
    question asked (its delivery in the same batch is refused: nobody has answered it yet),
    and an escalation on a chunk with a cross-graph newest transition — proves the loaded-once-per-batch state preserves the per-fact
    publish contract (``bzh:bulk-reconstitution``):
    one frame per applied fact in batch order, each with its own cause and key, a
    question-asked frame just before its chunk-changed, the ``route_created:<id>`` key on
    the lease re-mint, ``prev_status`` fixed to the pre-batch snapshot, and — since publish
    only ever runs once ingest has landed every fact — every frame for the same chunk
    carrying identical post-batch ``status``/``node``/``prev_node``/``runner_id``/``graph_id``."""
    hub = build_hub(tmp_path)
    # Both custom graphs mint before any chunk does (``bzh:``-adjacent test convention):
    # the packaged default graph is itself named "default-delivery" and shares this
    # suite's ``FixedClock`` instant with any re-mint of that name, so "newest of that
    # name" only resolves deterministically to the fresh mint when no chunk (whose own id
    # allocation interleaves with the graphs') exists yet to perturb the tie-break.
    assert hub.client.post("/api/graphs", json={"definition_yaml": _MIGRATE_TARGET_YAML}).status_code == 201
    assert hub.client.post("/api/graphs", json={"definition_yaml": _MIGRATE_SRC_YAML}).status_code == 201

    # Every chunk is held by the batch's own runner: a fact from any other runner is refused.
    chunk_l = _claim(hub, "L", runner_id="fleet-batch")
    chunk_q = _claim(hub, "Q", runner_id="fleet-batch")

    # A migrated chunk: its newest transition landed in the source graph, but it is now
    # pinned to the target — the cross-graph ``from_graph`` case.
    chunk_m = ingest(hub, [{"source": "default", "ref": "M"}])
    claim_m = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_m, "runner_id": "fleet-batch", "workspace_id": "w-fb", "environment_ids": ["e"]},
    )
    assert claim_m.status_code == 201, claim_m.text
    assess_node_id = claim_m.json()["envelope"]["node"]["node_id"]
    handoff = hub.client.post(
        f"/api/fleet/chunks/{chunk_m}/completions",
        json={
            "choice": "pass",
            "epoch": 1,
            "runner_id": "fleet-batch",
            "from_node_id": assess_node_id,
            "artifacts": [],
        },
    )
    assert handoff.status_code == 200, handoff.text
    handoff_node_id = handoff.json()["next_envelope"]["node"]["node_id"]
    migrated = hub.client.post(
        f"/api/fleet/chunks/{chunk_m}/completions",
        json={
            "choice": "migrate",
            "epoch": 1,
            "runner_id": "fleet-batch",
            "from_node_id": handoff_node_id,
            "artifacts": [],
        },
    )
    assert migrated.status_code == 200, migrated.text
    assert migrated.json()["outcome"] == "migrated"

    # An earlier question on Q, already answered by a person, so its delivery applies in the batch.
    asked = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "fleet-batch",
            "facts": [
                {
                    "seq": 1,
                    "kind": "question.asked",
                    "payload": {
                        "question_id": "qn_0",
                        "chunk_id": chunk_q,
                        "node_id": "nd_build",
                        "session_id": "sess-0",
                        "runner_id": "fleet-batch",
                        "epoch": 1,
                        "question": "Which base?",
                        "options": ["main", "dev"],
                        "asked_at": "2026-07-13T00:00:00+00:00",
                    },
                }
            ],
        },
    )
    assert asked.status_code == 200 and asked.json()["applied"] == [1], asked.text
    answered = hub.client.post("/api/questions/qn_0/answers", json={"answer": "main"})
    assert answered.status_code == 201, answered.text

    l_status_before = _status_of(hub, chunk_l)
    q_status_before = _status_of(hub, chunk_q)
    m_status_before = _status_of(hub, chunk_m)

    since = hub.events.latest_id()
    resp = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "fleet-batch",
            "facts": [
                {"seq": 2, "kind": "lease.minted", "payload": {"chunk_id": chunk_l, "epoch": 2}},
                {
                    "seq": 3,
                    "kind": "escalation.recorded",
                    "payload": {"chunk_id": chunk_q, "epoch": 1, "takeover_command": "cd wd && q"},
                },
                {
                    "seq": 4,
                    "kind": "question.asked",
                    "payload": {
                        "question_id": "qn_1",
                        "chunk_id": chunk_q,
                        "node_id": "nd_build",
                        "session_id": "sess-1",
                        "runner_id": "fleet-batch",
                        "epoch": 1,
                        "question": "Which API?",
                        "options": ["rest", "graphql"],
                        "asked_at": "2026-07-13T00:00:00+00:00",
                    },
                },
                {"seq": 5, "kind": "answer.delivered", "payload": {"question_id": "qn_0", "chunk_id": chunk_q}},
                {
                    "seq": 6,
                    "kind": "escalation.recorded",
                    "payload": {"chunk_id": chunk_m, "epoch": 1, "takeover_command": "cd wd && m"},
                },
                # Delivery of a question nobody has answered yet is refused, alone.
                {"seq": 7, "kind": "answer.delivered", "payload": {"question_id": "qn_1", "chunk_id": chunk_q}},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] == [2, 3, 4, 5, 6]
    assert resp.json()["rejected"] == [7]

    frames = _all_frames(hub, since=since)
    kinds = [f["event"] for f in frames]
    assert kinds == [
        HubEventType.CHUNK_CHANGED,
        HubEventType.CHUNK_CHANGED,
        HubEventType.QUESTION_ASKED,
        HubEventType.CHUNK_CHANGED,
        HubEventType.CHUNK_CHANGED,
        HubEventType.CHUNK_CHANGED,
    ]

    lease_frame, escalate_q_frame, question_asked_frame, question_frame, answer_frame, escalate_m_frame = frames

    assert lease_frame["chunk_id"] == chunk_l
    assert lease_frame["cause"] == "claimed"
    assert lease_frame["key"].startswith("route_created:")
    assert lease_frame["prev_status"] == l_status_before

    assert escalate_q_frame["chunk_id"] == chunk_q
    assert escalate_q_frame["cause"] == "escalated"
    assert escalate_q_frame["key"].startswith("escalations:")
    assert escalate_q_frame["prev_status"] == q_status_before

    assert question_asked_frame["chunk_id"] == chunk_q
    assert question_asked_frame["question_id"] == "qn_1"

    assert question_frame["chunk_id"] == chunk_q
    assert question_frame["cause"] == "question-asked"
    assert question_frame["key"] == "questions:qn_1"
    assert question_frame["prev_status"] == q_status_before

    assert answer_frame["chunk_id"] == chunk_q
    assert answer_frame["cause"] == "question-answered"
    assert answer_frame["key"] == "question_answers:qn_0"
    assert answer_frame["prev_status"] == q_status_before

    # publish() only runs after every fact in the batch has already landed, so Q's three
    # frames all reload the same final post-batch state — differing only in cause/key.
    for field in ("status", "node", "prev_node", "runner_id", "graph_id"):
        assert escalate_q_frame.get(field) == question_frame.get(field) == answer_frame.get(field)

    assert escalate_m_frame["chunk_id"] == chunk_m
    assert escalate_m_frame["cause"] == "escalated"
    assert escalate_m_frame["key"].startswith("escalations:")
    assert escalate_m_frame["prev_status"] == m_status_before
    # The cross-graph resolution: `prev_node` reads from the source graph (`assess`),
    # `node` from the chunk's post-migration pin (`handle`).
    assert escalate_m_frame["prev_node"] == "assess"
    assert escalate_m_frame["node"] == "handle"

    # A replay of the whole batch alongside one fresh fact: only the fresh one publishes.
    since_replay = hub.events.latest_id()
    replay = hub.client.post(
        "/api/fleet/events",
        json={
            "runner_id": "fleet-batch",
            "facts": [
                {"seq": 2, "kind": "lease.minted", "payload": {"chunk_id": chunk_l, "epoch": 2}},
                {"seq": 6, "kind": "escalation.recorded", "payload": {"chunk_id": chunk_m, "epoch": 1}},
                {"seq": 8, "kind": "lease.minted", "payload": {"chunk_id": chunk_l, "epoch": 3}},
            ],
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["applied"] == [8]
    assert replay.json()["already_applied"] == [2, 6]
    replay_frames = _chunk_changed_frames(hub, since=since_replay)
    assert len(replay_frames) == 1
    assert replay_frames[0]["chunk_id"] == chunk_l


# --- singular sites keep their own statement counts ---------------------------------


def test_delete_routes_degrade_branch_query_count_is_unaffected(tmp_path: Path) -> None:
    """``DELETE /api/chunks/{id}``'s degrade branch (the gone-chunk read ``ChunkFrameState``
    skips ``from_graph``/route reads for) issues a pinned statement count, including the row
    locks ``DeleteService`` takes first inside its own write transaction (including creation
    of the dependency lock key), that transaction's open-tenant check, its fresh re-read of the chunk under those locks
    (``bzh:store-exclusive-write``), and the delete's end of any live ``step_starts`` row."""
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "del"}], promote=False)

    def call() -> None:
        resp = hub.client.request("DELETE", f"/api/chunks/{chunk_id}", json={})
        assert resp.status_code == 202, resp.text

    assert count_queries(hub.engine, call) == 78


def test_before_many_snapshots_carry_prev_status_only_and_read_fewer_statements(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    ids = _seed_scale(hub, 3)

    with capture_statements(hub.engine) as narrow:
        snapshots = ChunkChanged.before_many(hub.default_adapter(ChunkFrameLoader), [*ids, "ch_never_minted"])
    with capture_statements(hub.engine) as wide:
        hub.default_adapter(IReadChunkFactsRepository).load_facts_for(ids)

    assert {chunk_id: snapshot.prev_status for chunk_id, snapshot in snapshots.items()} == {
        **dict.fromkeys(ids, "running"),
        "ch_never_minted": None,
    }
    assert all(snapshot.facts is None for snapshot in snapshots.values())
    assert len(narrow) < len(wide)


# --- off-pin transition graphs read once per batch ----------------------------------

#: The migration target, two nodes deep, so a transition lands in it after the migration and the source
#: graph's ``assess -> handoff`` transition is older than the newest one.
_MIGRATE_DEEP_TARGET_YAML = """
name: migrate-target
entry: handle
nodes:
  handle:
    executor: runner
    prompt: Handle.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Wrap up.
          to: wrap
  wrap:
    executor: runner
    prompt: Wrap.
    judgement:
      prompt: Assess.
      choices:
        pass:
          description: Done.
          to: done
"""


def _complete(hub: HubHarness, chunk_id: str, choice: str, from_node_id: str) -> dict[str, Any]:
    resp = hub.client.post(
        f"/api/fleet/chunks/{chunk_id}/completions",
        json={"choice": choice, "epoch": 1, "runner_id": "off-pin", "from_node_id": from_node_id, "artifacts": []},
    )
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _seed_migrated(hub: HubHarness, m: int) -> list[str]:
    """``m`` chunks each walked ``assess -> handoff`` in the source graph, migrated onto the target, then
    ``handle -> wrap`` there — so the source graph is off-pin and names only an older transition."""
    assert hub.client.post("/api/graphs", json={"definition_yaml": _MIGRATE_DEEP_TARGET_YAML}).status_code == 201
    assert hub.client.post("/api/graphs", json={"definition_yaml": _MIGRATE_SRC_YAML}).status_code == 201
    ids: list[str] = []
    for i in range(m):
        chunk_id = ingest(hub, [{"source": "default", "ref": f"op{i}"}])
        claim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": chunk_id, "runner_id": "off-pin", "workspace_id": "w-op", "environment_ids": ["e"]},
        )
        assert claim.status_code == 201, claim.text
        handoff = _complete(hub, chunk_id, "pass", claim.json()["envelope"]["node"]["node_id"])
        migrated = _complete(hub, chunk_id, "migrate", handoff["next_envelope"]["node"]["node_id"])
        assert migrated["outcome"] == "migrated"
        reclaim = hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": chunk_id, "runner_id": "off-pin", "workspace_id": "w-op", "environment_ids": ["e"]},
        )
        assert reclaim.status_code == 201, reclaim.text
        _complete(hub, chunk_id, "pass", reclaim.json()["envelope"]["node"]["node_id"])
        ids.append(chunk_id)
    return ids


def _publish_oldest_transitions(hub: HubHarness, ids: list[str]) -> None:
    """Each chunk's frame keyed on its oldest transition — the one in its off-pin source graph."""
    loader = hub.default_adapter(ChunkFrameLoader)
    states = loader.states(ids)
    for chunk_id in ids:
        oldest = states[chunk_id].facts.transitions[0]
        loader.publish(
            chunk_id, states[chunk_id], prev_status=None, cause=None, key=f"transitions:{oldest.transition_id}"
        )


def test_off_pin_transition_graph_reads_are_independent_of_batch_size(tmp_path: Path) -> None:
    """A batch whose keyed transitions name an off-pin graph older than each chunk's newest transition reads
    that graph inside ``states``' one graph read, never once per published item (``bzh:bulk-reconstitution``):
    graph statements and total statements stay equal at 2 and 6 chunks, and every frame's
    ``transition_from``/``transition_to`` carry the off-pin graph's node names."""
    counts: dict[int, tuple[int, int]] = {}
    for m in (2, 6):
        (tmp_path / str(m)).mkdir()
        hub = build_hub(tmp_path / str(m))
        ids = _seed_migrated(hub, m)
        since = hub.events.latest_id()
        with capture_statements(hub.engine) as statements:
            _publish_oldest_transitions(hub, ids)
        graph_reads = sum(1 for sql, _ in statements if "FROM graph" in sql)
        counts[m] = (graph_reads, len(statements))

        frames = _chunk_changed_frames(hub, since=since)
        assert [f["chunk_id"] for f in frames] == ids
        assert all((f["transition_from"], f["transition_to"]) == ("assess", "handoff") for f in frames)
    assert counts[2] == counts[6]
