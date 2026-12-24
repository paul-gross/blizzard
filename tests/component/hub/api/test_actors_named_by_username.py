"""Records name who acted by user id, and whatever leaves the hub names them by their current username.

The views, refusals, activity rows and runner reads a store written under usernames renders read the same once the
actors-by-id revision rewrites those usernames to ids, and the same again after its downgrade; a renamed person's
acts follow the new username onto the chunk's views and the next live update (component tier)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from tests.support.gate_decisions import (
    _open_decision,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.gate_decisions
)
from tests.support.scaffolding import (
    MIGRATION_CLOCK,
    HubHarness,
    build_hub,
    emitted_events,
    ingest,
    make_ready,
    report_escalation,
    report_lease,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Role
from winter_fleet.hub.runtime import Migrations

_PARENT = "20261215_1000_runner_requeue_notes"
_REVISION = "20261223_0900_actors_by_id"

#: Every column the revision rewrites, as the revision lists them.
_LISTED = (
    ("chunk_stopped", "stopped_by"),
    ("chunk_completed", "completed_by"),
    ("chunk_deleted", "deleted_by"),
    ("chunk_dependencies", "declared_by"),
    ("chunk_dependencies", "released_by"),
    ("question_answers", "answered_by"),
    ("decision_resolutions", "resolved_by"),
    ("requeues", "requeued_by"),
    ("chunk_restarts", "restarted_by"),
    ("chunk_pause_facts", "set_by"),
    ("hosts", "added_by"),
    ("host_lifecycle_facts", "set_by"),
    ("host_token_revocations", "revoked_by"),
    ("runner_registrations", "added_by"),
    ("runner_pause_facts", "set_by"),
    ("runner_lifecycle_facts", "set_by"),
    ("runner_token_revocations", "revoked_by"),
    ("runner_local_pause_facts", "set_by"),
    ("routine_lifecycle_facts", "set_by"),
    ("cadence_lifecycle_facts", "set_by"),
    ("scope_lifecycle_facts", "set_by"),
)

_ADA = "ada"


def _ok(resp: Any) -> dict[str, Any]:
    assert resp.status_code in (200, 201, 202), resp.text
    return resp.json()


def _claimed(hub: HubHarness, ref: str, runner_id: str) -> tuple[str, str]:
    chunk_id = ingest(hub, [{"source": "default", "ref": ref}], promote=False)
    make_ready(hub, chunk_id)
    claim = _ok(
        hub.client.post(
            "/api/fleet/routes",
            json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": [ref]},
        )
    )
    report_lease(hub, chunk_id, epoch=1, seq=1, runner_id=runner_id)
    return chunk_id, claim["envelope"]["node"]["node_id"]


def _ask(hub: HubHarness, chunk_id: str, node_id: str, runner_id: str) -> str:
    question = {
        "question_id": "qn_ada",
        "chunk_id": chunk_id,
        "node_id": node_id,
        "session_id": "sess-1",
        "runner_id": runner_id,
        "epoch": 1,
        "question": "Which API?",
        "options": ["rest", "graphql"],
        "asked_at": "2026-07-13T00:00:00+00:00",
    }
    _ok(hub.client.post("/api/questions", json=question))
    return "qn_ada"


class _World:
    """A hub where the operator did one of every act a view names, then held as if ``ada`` had done them."""

    def __init__(self, tmp_path: Path) -> None:
        self.hub = build_hub(tmp_path)
        hub = self.hub
        self.ada = seed_user(hub, username=_ADA, display_name="Ada Lovelace", role=Role.ADMIN).user_id
        # A person whose username is a hub word: rows the operator wrote stay the operator's.
        seed_user(hub, username="operator", role=Role.ADMIN)

        self.decision = _open_decision(hub)
        _ok(hub.client.post(f"/api/decisions/{self.decision}/resolutions", json={"choice": "approve"}))

        self.asked, node_id = _claimed(hub, "q1", "r2")
        self.question = _ask(hub, self.asked, node_id, "r2")
        _ok(hub.client.post(f"/api/questions/{self.question}/answers", json={"answer": "rest"}))

        self.requeued, _ = _claimed(hub, "rq1", "r3")
        ack = report_escalation(
            hub, self.requeued, epoch=1, seq=2, takeover_command="cd wd && claude --resume", runner_id="r3"
        )
        assert ack["applied"] == [2], ack
        _ok(hub.client.post(f"/api/chunks/{self.requeued}/requeues"))

        self.paused = ingest(hub, [{"source": "default", "ref": "p1"}])
        _ok(hub.client.post(f"/api/chunks/{self.paused}/pause", json={}))
        self.restarted = ingest(hub, [{"source": "default", "ref": "rs1"}])
        _ok(hub.client.post(f"/api/chunks/{self.restarted}/restart", json={}))

        self.dependent = ingest(hub, [{"source": "default", "ref": "d1"}], promote=False)
        self.prerequisite = ingest(hub, [{"source": "default", "ref": "d2"}], promote=False)
        _ok(
            hub.client.post(
                f"/api/chunks/{self.dependent}/dependencies", json={"prerequisite_chunk_id": self.prerequisite}
            )
        )

        host = _ok(hub.client.post("/api/hosts", json={"name": "box"}))
        _ok(hub.client.post(f"/api/hosts/{host['host_id']}/retire", json={}))
        runner = _ok(hub.client.post("/api/runners", json={"name": "spare"}))
        self.runner_id = runner["runner_id"]
        _ok(hub.client.post(f"/api/runners/{self.runner_id}/pause", json={}))
        _ok(hub.client.post(f"/api/runners/{self.runner_id}/retire", json={}))

        deleted = ingest(hub, [{"source": "default", "ref": "x1"}])
        _ok(hub.client.request("DELETE", f"/api/chunks/{deleted}", json={}))

        # As the release before wrote them: every act above under ada's username.
        with hub.engine.begin() as conn:
            for table, column in _LISTED:
                conn.execute(
                    sa.text(f"UPDATE {table} SET {column} = :name WHERE {column} = 'operator'"), {"name": _ADA}
                )

        # One act after: the operator's own, whatever user has that name.
        self.operators = ingest(hub, [{"source": "default", "ref": "op1"}])
        _ok(hub.client.post(f"/api/chunks/{self.operators}/pause", json={}))

    def migrations(self) -> Any:
        assert self.hub.config is not None
        return Migrations(self.hub.config, MIGRATION_CLOCK).runner

    def actors(self) -> set[str]:
        with self.hub.engine.connect() as conn:
            return {
                value
                for table, column in _LISTED
                for value in conn.execute(sa.text(f"SELECT {column} FROM {table}")).scalars()
                if value is not None
            }

    def pages(self) -> dict[str, Any]:
        """Every read naming a person, as the hub answers it — a refusal included, which writes nothing."""
        client = self.hub.client
        chunks = (self.decision_chunk(), self.asked, self.requeued, self.paused, self.restarted, self.operators)
        statuses = "&".join(f"chunk_id={c}" for c in chunks)
        return {
            **{f"detail:{c}": client.get(f"/api/chunks/{c}").json() for c in chunks},
            "runner chunk detail": client.get(f"/api/fleet/chunks/{self.asked}").json(),
            "runner chunk statuses": client.get(f"/api/fleet/chunk-statuses?{statuses}").json(),
            "runner question poll": client.get(f"/api/fleet/questions/{self.question}").json(),
            "answer refusal": _refusal(client.post(f"/api/questions/{self.question}/answers", json={"answer": "x"})),
            "resolution refusal": _refusal(
                client.post(f"/api/decisions/{self.decision}/resolutions", json={"choice": "reject"})
            ),
            "standing dependency": client.post(
                f"/api/chunks/{self.dependent}/dependencies", json={"prerequisite_chunk_id": self.prerequisite}
            ).json(),
            "hosts": client.get("/api/hosts?include_retired=true").json(),
            "runners": client.get("/api/runners?include_retired=true").json(),
            "activity": client.get("/api/activity").json(),
        }

    def decision_chunk(self) -> str:
        with self.hub.engine.connect() as conn:
            return conn.execute(
                sa.text("SELECT chunk_id FROM decisions WHERE decision_id = :d"), {"d": self.decision}
            ).scalar_one()


def _refusal(resp: Any) -> dict[str, Any]:
    assert resp.status_code == 409, resp.text
    return resp.json()


def test_every_read_naming_a_person_reads_the_same_across_the_upgrade_and_its_downgrade(tmp_path: Path) -> None:
    world = _World(tmp_path)
    before = world.pages()
    assert _ADA in json.dumps(before) and "Ada Lovelace" not in json.dumps(before)
    runner = world.migrations()

    runner.downgrade(_PARENT)
    runner.upgrade("head")

    assert _ADA not in world.actors() and world.ada in world.actors()
    assert world.pages() == before
    runner.downgrade(_PARENT)
    assert world.ada not in world.actors()
    # This build reads the columns later revisions add: restore them, leaving the downgraded actor values as they are.
    with world.hub.engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num = :revision"), {"revision": _REVISION})
    runner.upgrade("head")
    assert world.ada not in world.actors()
    assert world.pages() == before


def test_the_operators_act_stays_the_operators_beside_a_user_named_operator(tmp_path: Path) -> None:
    world = _World(tmp_path)
    runner = world.migrations()

    runner.downgrade(_PARENT)
    runner.upgrade("head")

    detail = world.hub.client.get(f"/api/chunks/{world.operators}").json()
    assert detail["pause"]["by"] == "operator"
    with world.hub.engine.connect() as conn:
        held = conn.execute(
            sa.text("SELECT set_by FROM chunk_pause_facts WHERE chunk_id = :c"), {"c": world.operators}
        ).scalar_one()
    assert held == "operator"


def _chunk_frames(hub: HubHarness, since: int) -> list[tuple[str, str | None]]:
    """Each ``chunk-changed`` frame published after ``since``, as its cause and who it names as acting."""
    frames = [json.loads(e["data"]) for e in emitted_events(hub, since=since) if e["event"] == "chunk-changed"]
    return [(f["cause"], f.get("by")) for f in frames]


def _rename(hub: HubHarness, user_id: str, username: str) -> None:
    with hub.engine.begin() as conn:
        conn.execute(sa.text("UPDATE users SET username = :name WHERE id = :id"), {"name": username, "id": user_id})


def test_a_renamed_person_s_pause_shows_their_new_username_on_the_views_and_the_live_update(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    user = seed_user(hub, username=_ADA, display_name="Ada Lovelace", role=Role.ADMIN)
    assert user.user_id != user.username
    hub.client.cookies.set("bz_session", seed_session(hub, user))
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    since = hub.events.latest_id()
    _ok(hub.client.post(f"/api/chunks/{chunk_id}/pause", json={}))
    assert _chunk_frames(hub, since) == [("paused", _ADA)]
    assert _ok(hub.client.get(f"/api/chunks/{chunk_id}"))["pause"]["by"] == _ADA

    _rename(hub, user.user_id, "countess")

    assert _ok(hub.client.get(f"/api/chunks/{chunk_id}"))["pause"]["by"] == "countess"
    since = hub.events.latest_id()
    _ok(hub.client.post(f"/api/chunks/{chunk_id}/resume", json={}))
    _ok(hub.client.post(f"/api/chunks/{chunk_id}/pause", json={}))
    assert _chunk_frames(hub, since) == [("resumed", "countess"), ("paused", "countess")]
    assert _ok(hub.client.get(f"/api/chunks/{chunk_id}"))["pause"]["by"] == "countess"
    _ok(hub.client.post(f"/api/chunks/{chunk_id}/resume", json={}))
    since = hub.events.latest_id()
    _ok(hub.client.request("DELETE", f"/api/chunks/{chunk_id}", json={}))
    assert _chunk_frames(hub, since) == [("deleted", "countess")]
    [deleted] = [
        row
        for row in _ok(hub.client.get("/api/activity"))["activity"]
        if row["chunk_id"] == chunk_id and row.get("cause") == "deleted"
    ]
    assert deleted["by"] == "countess"
