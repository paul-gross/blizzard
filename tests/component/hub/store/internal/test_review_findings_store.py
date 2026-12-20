"""``ReviewFindingsStore`` — the review-findings-materialization repository — driven through
``write_review_plan`` over the hub's own repositories (component tier). Migrated-to-head sqlite-on-disk — the
``tests/component/hub/store/internal/test_garden_delivery_store.py`` shape."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Connection, Engine, FromClause, Select

from tests.support.delivery_writes import ReviewFindingsWrites
from tests.support.scaffolding import (
    chunk_unit,
    hub_scoped,
    hub_store_connections,
    migrated_hub_at,
    seed_chunk,
    seed_graph,
    stamp,
)
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.garden.review.materialize import (
    NewReviewFinding,
    NewReviewFindingFact,
    ReviewFindingsOutcome,
    ReviewFindingsPlan,
)
from winter_fleet.hub.store.schema import artifacts, chunks, config_changes, finding_facts, findings, scopes
from winter_fleet.hub.store.scoped import ScopedStatements

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store_and_engine(tmp_path: Path) -> tuple[ReviewFindingsWrites, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        conn.execute(sa.insert(scopes).values(stamp(scopes, slug="blizzard", description="", created_at=_NOW)))
        seed_graph(conn, "gr_1", at=_NOW)
        seed_chunk(conn, "ch_1", graph_id="gr_1", at=_NOW)
    store_connections = hub_store_connections(engine)
    return ReviewFindingsWrites(store_connections), engine


def _plan(*, chunk_id: str = "ch_1", node_id: str = "nd_1", epoch: int = 1, at: datetime = _NOW) -> ReviewFindingsPlan:
    return ReviewFindingsPlan(
        chunk_id=chunk_id,
        node_id=node_id,
        node_name="record-findings",
        epoch=epoch,
        at=at,
        new_findings=[
            NewReviewFinding(
                finding_id="fin_1",
                scope_slug="blizzard",
                class_="correctness",
                locus="a.py:1",
                summary="s1",
                severity="should-fix",
                raised_by_chunk_id="ch_1",
            )
        ],
        facts=[NewReviewFindingFact(finding_id="fin_1", ref="F1")],
    )


def test_deliver_writes_every_row(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)

    with chunk_unit(hub_store_connections(engine), "ch_1") as unit:
        outcome = store.deliver(_plan(), admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert outcome is ReviewFindingsOutcome.RECORDED
    with engine.connect() as conn:
        finding_rows = conn.execute(hub_scoped(sa.select(findings))).all()
        assert len(finding_rows) == 1
        row = finding_rows[0]
        assert row.finding_id == "fin_1"
        assert row.routine_name is None
        assert row.scope_slug == "blizzard"
        assert row.class_ == "correctness"
        assert row.locus == "a.py:1"
        assert row.summary == "s1"
        assert row.source == "review"
        assert row.severity == "should-fix"
        assert row.raised_by_chunk_id == "ch_1"

        fact_rows = conn.execute(hub_scoped(sa.select(finding_facts))).all()
        assert len(fact_rows) == 1
        assert fact_rows[0].finding_id == "fin_1"
        assert fact_rows[0].kind == "add"
        assert fact_rows[0].finding_set_id is None
        assert fact_rows[0].ref == "F1"

        marker_rows = conn.execute(
            hub_scoped(sa.select(artifacts).where(artifacts.c.name == "review-findings-delivered"))
        ).all()
        assert len(marker_rows) == 1
        assert marker_rows[0].chunk_id == "ch_1"
        assert marker_rows[0].node_id == "nd_1"
        assert marker_rows[0].epoch == 1
        assert json.loads(marker_rows[0].data) == {
            "outcome": "minted",
            "findings": [{"ref": "F1", "finding_id": "fin_1", "scope_slug": "blizzard"}],
        }


def test_deliver_mints_an_unseen_scope_in_the_same_transaction(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    plan = ReviewFindingsPlan(
        chunk_id="ch_1",
        node_id="nd_1",
        node_name="record-findings",
        epoch=1,
        at=_NOW,
        new_scope_description="Minted by review delivery on chunk ch_1",
        new_findings=[
            NewReviewFinding(
                finding_id="fin_1",
                scope_slug="brand-new",
                class_="correctness",
                locus="a.py:1",
                summary="s1",
                severity="should-fix",
                raised_by_chunk_id="ch_1",
            )
        ],
        facts=[NewReviewFindingFact(finding_id="fin_1", ref="F1")],
    )

    with chunk_unit(hub_store_connections(engine), plan.chunk_id) as unit:
        outcome = store.deliver(plan, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert outcome is ReviewFindingsOutcome.RECORDED
    with engine.connect() as conn:
        scope_row = conn.execute(hub_scoped(sa.select(scopes).where(scopes.c.slug == "brand-new"))).one()
        assert "ch_1" in scope_row.description
        chunk_project = conn.execute(
            hub_scoped(sa.select(chunks.c.project_id).where(chunks.c.chunk_id == "ch_1"))
        ).scalar_one()
        minted = sa.select(config_changes.c.op, config_changes.c.project_id).where(
            config_changes.c.record_kind == "scope", config_changes.c.record_key == "brand-new"
        )
        change = conn.execute(hub_scoped(minted)).one()
    assert scope_row.project_id == chunk_project
    assert (change.op, change.project_id) == ("create", chunk_project)


def test_deliver_does_not_re_mint_an_existing_scope(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)

    with chunk_unit(hub_store_connections(engine), "ch_1") as unit:
        store.deliver(_plan(), admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    with engine.connect() as conn:
        scope_row = conn.execute(hub_scoped(sa.select(scopes).where(scopes.c.slug == "blizzard"))).one()
        assert scope_row.description == ""  # the pre-seeded description survives untouched


def test_deliver_on_an_empty_plan_still_writes_a_marker_and_nothing_else(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    plan = ReviewFindingsPlan(chunk_id="ch_1", node_id="nd_1", node_name="record-findings", epoch=1, at=_NOW)

    with chunk_unit(hub_store_connections(engine), plan.chunk_id) as unit:
        outcome = store.deliver(plan, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert outcome is ReviewFindingsOutcome.RECORDED
    with engine.connect() as conn:
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(findings))).scalar_one() == 0
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(finding_facts))).scalar_one() == 0
        marker_rows = conn.execute(
            hub_scoped(sa.select(artifacts).where(artifacts.c.name == "review-findings-delivered"))
        ).all()
        assert len(marker_rows) == 1
        assert json.loads(marker_rows[0].data) == {"outcome": "none-deferred", "findings": []}


def test_deliver_replay_mints_nothing_new(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    plan = _plan()
    with chunk_unit(hub_store_connections(engine), plan.chunk_id) as unit:
        first = store.deliver(plan, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)
    assert first is ReviewFindingsOutcome.RECORDED
    marker = sa.select(artifacts.c.data).where(artifacts.c.name == "review-findings-delivered")
    with engine.connect() as conn:
        written = conn.execute(hub_scoped(marker)).scalar_one()

    with chunk_unit(hub_store_connections(engine), plan.chunk_id) as unit:
        second = store.deliver(plan, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert second is ReviewFindingsOutcome.ALREADY_RECORDED
    with engine.connect() as conn:
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(findings))).scalar_one() == 1
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(finding_facts))).scalar_one() == 1
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(artifacts))).scalar_one() == 1
        assert conn.execute(hub_scoped(marker)).scalar_one() == written


def test_a_failure_writing_the_marker_leaves_no_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The marker and the findings it names commit together or not at all."""
    store, engine = _store_and_engine(tmp_path)

    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("marker write failed")

    monkeypatch.setattr(store.delivery, "record_marker", _boom)

    with pytest.raises(RuntimeError), chunk_unit(hub_store_connections(engine), "ch_1") as unit:
        store.deliver(_plan(), admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    with engine.connect() as conn:
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(findings))).scalar_one() == 0


def test_deliver_survives_a_racing_mint_of_the_same_unseen_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two concurrent mints of the same brand-new scope is invisible on sqlite, which
    serializes writers — forced here by spoofing the guard `select` after a
    racing writer already committed it, so the insert collides for real."""
    store, engine = _store_and_engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(sa.insert(scopes).values(stamp(scopes, slug="brand-new", description="winner", created_at=_NOW)))

    import winter_fleet.hub.store.internal.review_findings_store as module

    real_statements_of = module.statements_of

    class _BlindToScopes:
        """The connection's own builders, except a read of ``scopes`` finds nothing."""

        def __init__(self, stmts: ScopedStatements) -> None:
            self._stmts = stmts

        def __getattr__(self, name: str) -> Any:
            return getattr(self._stmts, name)

        def select(self, from_: FromClause, *cols: Any) -> Select[Any]:
            stmt = self._stmts.select(from_, *cols)
            return stmt.where(sa.literal(False)) if from_ is scopes else stmt

    def blind_statements_of(conn: Connection) -> _BlindToScopes:
        return _BlindToScopes(real_statements_of(conn))

    monkeypatch.setattr(module, "statements_of", blind_statements_of)

    plan = ReviewFindingsPlan(
        chunk_id="ch_1",
        node_id="nd_1",
        node_name="record-findings",
        epoch=1,
        at=_NOW,
        new_scope_description="loser",
        new_findings=[
            NewReviewFinding(
                finding_id="fin_1",
                scope_slug="brand-new",
                class_="correctness",
                locus="a.py:1",
                summary="s1",
                severity="should-fix",
                raised_by_chunk_id="ch_1",
            )
        ],
        facts=[NewReviewFindingFact(finding_id="fin_1", ref="F1")],
    )

    with chunk_unit(hub_store_connections(engine), plan.chunk_id) as unit:
        outcome = store.deliver(plan, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert outcome is ReviewFindingsOutcome.RECORDED
    with engine.connect() as conn:
        scope_row = conn.execute(hub_scoped(sa.select(scopes).where(scopes.c.slug == "brand-new"))).one()
        assert scope_row.description == "winner"
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(findings))).scalar_one() == 1
        marker_rows = conn.execute(
            hub_scoped(sa.select(artifacts).where(artifacts.c.name == "review-findings-delivered"))
        ).all()
        assert len(marker_rows) == 1


def test_deliver_from_a_fresh_node_and_epoch_is_still_already_recorded(tmp_path: Path) -> None:
    """The idempotence key is `chunk_id` alone, not `(chunk_id, node_id, epoch)` —
    unlike garden delivery, a fresh node/epoch visit for a chunk that already delivered
    stays a no-op."""
    store, engine = _store_and_engine(tmp_path)
    with chunk_unit(hub_store_connections(engine), "ch_1") as unit:
        assert (
            store.deliver(_plan(), admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)
            is ReviewFindingsOutcome.RECORDED
        )

    second = _plan(node_id="nd_2", epoch=2)
    with chunk_unit(hub_store_connections(engine), second.chunk_id) as unit:
        outcome = store.deliver(second, admission=EpochAdmission.AT_OR_ABOVE, terminal=False, transaction=unit)

    assert outcome is ReviewFindingsOutcome.ALREADY_RECORDED
    with engine.connect() as conn:
        assert conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(findings))).scalar_one() == 1
        marker_rows = conn.execute(
            hub_scoped(sa.select(artifacts).where(artifacts.c.name == "review-findings-delivered"))
        ).all()
        assert len(marker_rows) == 1  # no fresh marker written on an already-delivered chunk
