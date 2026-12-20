"""The runner's own mirror of a graph mint's ``artifacts:`` declarations — pinned at
lease mint, insert-if-absent, keyed on the mint's own ``graph_id`` rather than the lease.
``Spawner._mint`` is the only write site, ordered before the mint transaction."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import SQLAlchemyError

from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    claimed_outcome,
    make_context,
    make_envelope,
    make_store,
)
from tests.support.takeover_unit import connection_for_runner
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import QueueEntry
from winter_fleet.runner.leases.model import NewLease, NewMint
from winter_fleet.runner.lifecycle.artifacts import PinnedGraphArtifact
from winter_fleet.runner.loop.steps import Fill
from winter_fleet.runner.node_steps.envelope import Envelope, GraphArtifact
from winter_fleet.runner.transactions import LockedRunnerTransaction

_NOW = datetime(2026, 8, 17, 12, 0, 0, tzinfo=UTC)
_CHOICES = [("pass", "meets criteria"), ("fail", "does not")]
_HANDLE = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)


def _store(tmp_path: Path):
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _fill_ctx(store: SqlAlchemyRunnerStore, env: Envelope):
    hub = FakeHub()
    hub.queue = [QueueEntry(chunk_id="ch_1", graph_id=env.graph_id, position=0)]
    hub.claim_outcome = claimed_outcome("ch_1", env)
    provider = FakeProvider({"e1": "/ws/e1"})
    harness = FakeHarness(handle=_HANDLE, verdict="pass")
    return make_context(store, hub=hub, provider=provider, harness=harness, probe=FakeProbe())


# --- the repository seam directly -------------------------------------------


def test_record_graph_artifacts_lands_rows_keyed_on_graph_id_in_authored_order(tmp_path: Path):
    store = _store(tmp_path)
    store.record_graph_artifacts(
        graph_id="gr_a",
        artifacts=[
            PinnedGraphArtifact(name="zulu", ordinal=0, kind=ArtifactKind.ASSET, content="be zulu"),
            PinnedGraphArtifact(name="alpha", ordinal=1, kind=ArtifactKind.ASSET, content="be alpha"),
        ],
        recorded_at=_NOW,
    )
    rows = store.graph_artifacts_for_graph("gr_a")
    assert [r.name for r in rows] == ["zulu", "alpha"]
    assert rows[0].kind == ArtifactKind.ASSET
    assert rows[0].content == "be zulu"


def test_record_graph_artifacts_is_a_no_op_for_an_already_recorded_graph_id(tmp_path: Path):
    """Insert-if-absent: a second lease against the same mint calls this again with
    the same ``graph_id``. The second call's content deliberately differs from the first's —
    a guard that merely no-ops on identical content would still let this through."""
    store = _store(tmp_path)
    store.record_graph_artifacts(
        graph_id="gr_a",
        artifacts=[PinnedGraphArtifact(name="rubric", ordinal=0, kind=ArtifactKind.ASSET, content="first mint")],
        recorded_at=_NOW,
    )
    store.record_graph_artifacts(
        graph_id="gr_a",
        artifacts=[PinnedGraphArtifact(name="rubric", ordinal=0, kind=ArtifactKind.ASSET, content="unwritten")],
        recorded_at=_NOW,
    )
    assert [r.content for r in store.graph_artifacts_for_graph("gr_a")] == ["first mint"]


def test_a_failed_write_lands_no_partial_pin_for_a_later_call_to_freeze(tmp_path: Path):
    """The insert loop is one transaction: were a partial pin to
    commit, the insert-if-absent guard would see it and freeze the missing rows out forever.
    A repeated ``name`` trips the composite key partway through, standing in for any failure."""
    store = _store(tmp_path)
    with pytest.raises(SQLAlchemyError):
        store.record_graph_artifacts(
            graph_id="gr_a",
            artifacts=[
                PinnedGraphArtifact(name="docket", ordinal=0, kind=ArtifactKind.ASSET, content="landed"),
                PinnedGraphArtifact(name="docket", ordinal=1, kind=ArtifactKind.ASSET, content="collides"),
            ],
            recorded_at=_NOW,
        )
    assert store.graph_artifacts_for_graph("gr_a") == []

    store.record_graph_artifacts(
        graph_id="gr_a",
        artifacts=[PinnedGraphArtifact(name="docket", ordinal=0, kind=ArtifactKind.ASSET, content="retried")],
        recorded_at=_NOW,
    )
    assert [r.content for r in store.graph_artifacts_for_graph("gr_a")] == ["retried"]


def test_a_superseded_mints_rows_survive_a_later_mints_write(tmp_path: Path):
    """The mirror is keyed on ``graph_id``: writing a newer mint's rows leaves the
    superseded mint's rows untouched."""
    store = _store(tmp_path)
    store.record_graph_artifacts(
        graph_id="gr_old",
        artifacts=[PinnedGraphArtifact(name="docket", ordinal=0, kind=ArtifactKind.ASSET, content="old docket")],
        recorded_at=_NOW,
    )
    store.record_graph_artifacts(
        graph_id="gr_new",
        artifacts=[PinnedGraphArtifact(name="docket", ordinal=0, kind=ArtifactKind.ASSET, content="new docket")],
        recorded_at=_NOW,
    )
    assert [r.content for r in store.graph_artifacts_for_graph("gr_old")] == ["old docket"]
    assert [r.content for r in store.graph_artifacts_for_graph("gr_new")] == ["new docket"]


# --- Spawner._mint, the real write site --------------------------------------


def test_fill_pins_the_mints_graph_artifacts_keyed_on_the_envelopes_graph_id(tmp_path: Path):
    store = _store(tmp_path)
    env = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        graph_artifacts=[
            GraphArtifact(name="zulu", kind=ArtifactKind.ASSET, content="be zulu"),
            GraphArtifact(name="alpha", kind=ArtifactKind.ASSET, content="be alpha"),
        ],
    )
    Fill(_fill_ctx(store, env)).run()

    rows = store.graph_artifacts_for_graph(env.graph_id)
    assert [r.name for r in rows] == ["zulu", "alpha"]
    assert [r.content for r in rows] == ["be zulu", "be alpha"]


def test_mint_writes_graph_artifacts_before_recording_the_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The pin must land BEFORE the mint transaction, so a crash between the two leaves only
    an orphan row a retry re-writes identically. Swap the order and this reds: at the
    instant the mint transaction runs, the pin would not exist yet."""
    store = _store(tmp_path)
    env = make_envelope(
        "ch_1",
        "build",
        node_id="nd_build",
        choices=_CHOICES,
        graph_artifacts=[GraphArtifact(name="docket", kind=ArtifactKind.ASSET, content="be thorough")],
    )
    ctx = _fill_ctx(store, env)

    seen_at_lease_write: list[list[PinnedGraphArtifact]] = []
    original_record_mint = store.record_mint

    def _spy(mint: NewMint, *, transaction: LockedRunnerTransaction | None = None) -> int:
        seen_at_lease_write.append(store.graph_artifacts_for_graph(mint.lease.graph_id))
        return original_record_mint(mint, transaction=transaction)

    monkeypatch.setattr(store, "record_mint", _spy)
    Fill(ctx).run()

    assert len(seen_at_lease_write) == 1
    assert [a.name for a in seen_at_lease_write[0]] == ["docket"]


def test_a_fault_inside_the_mint_transaction_leaves_no_lease_owner_token_or_fact(tmp_path: Path):
    """The lease, its owner, its ``lease.minted`` fact and the token composed beside them in the mint's unit commit
    together: a fault at the mint's last write (the outbox row is forced to fail) rolls the rest back with it."""
    store = _store(tmp_path)
    mint = _a_mint()
    bad = NewMint(
        lease=mint.lease,
        harness_id=mint.harness_id,
        fact_kind=None,  # pyright: ignore[reportArgumentType]  # deliberately ill-typed: NOT NULL column: the outbox insert, last of the four, fails
        fact_payload=mint.fact_payload,
    )

    with pytest.raises(SQLAlchemyError), connection_for_runner(store) as transaction:
        store.record_lease_token(mint.lease.lease_id, "hash-1", _NOW, transaction=transaction)
        store.record_mint(bad, transaction=transaction)

    assert store.lease(mint.lease.lease_id) is None
    assert store.lease_token_hash(mint.lease.lease_id) is None
    assert store.pending_outbound() == []

    with connection_for_runner(store) as transaction:
        seq = store.record_mint(mint, transaction=transaction)
        store.record_lease_token(mint.lease.lease_id, "hash-1", _NOW, transaction=transaction)
    lease = store.lease(mint.lease.lease_id)
    assert lease is not None
    assert lease.harness_id == "claude-code"
    assert store.lease_token_hash(mint.lease.lease_id) == "hash-1"
    assert [f.seq for f in store.pending_outbound()] == [seq]


def _a_mint() -> NewMint:
    return NewMint(
        lease=NewLease(
            lease_id="lease_1",
            chunk_id="ch_1",
            graph_id="gr_1",
            node_id="nd_build",
            node_name="build",
            epoch=1,
            retries_max=2,
            created_at=_NOW,
        ),
        harness_id="claude-code",
        fact_kind="lease.minted",
        fact_payload="{}",
    )
