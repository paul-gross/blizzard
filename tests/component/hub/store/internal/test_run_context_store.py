"""``RunContextStore`` — the run-context repository (component
tier). Migrated-to-head sqlite-on-disk — the ``tests/component/hub/store/internal/test_garden_proposal_store.py``
shape."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import Engine

from tests.support.scaffolding import (
    default_project,
    default_tenant,
    hub_store_connections,
    migrated_hub_at,
    seed_graph,
    seed_work_item,
)
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import Chunk, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.garden.run_context import RunContext
from winter_fleet.hub.store.internal.run_context_store import RunContextStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _store_and_items(tmp_path: Path) -> tuple[RunContextStore, WorkItemStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO scopes (scope_id, slug, description, created_at, tenant_id, project_id)"
                " VALUES ('scp_blizzard', 'blizzard', '', :now, :tenant, :project)"
            ),
            {"now": _NOW, "tenant": default_tenant(engine), "project": default_project(engine)},
        )
        seed_graph(conn, "gr_1", at=_NOW)
    store_connections = hub_store_connections(engine)
    return RunContextStore(store_connections), WorkItemStore(store_connections), engine


def test_record_then_for_chunk_round_trips(tmp_path: Path) -> None:
    runs, _, engine = _store_and_items(tmp_path)
    item = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_NOW)
    context = RunContext(
        project_id=default_project(engine), routine_name="nightly", scope_slug="blizzard", mode="dry_run"
    )

    runs.record(item.work_item_id, context)

    chunk = Chunk(
        chunk_id="ch_probe", graph_id="gr_1", work_refs=[WorkRef(source=item.source, ref=item.ref)], minted_at=_NOW
    )
    assert runs.for_chunk(chunk) == context


def test_for_chunk_resolves_through_the_chunks_first_work_ref(tmp_path: Path) -> None:
    """A chunk naming more than one work ref still resolves off ``work_refs[0]``."""
    runs, _, engine = _store_and_items(tmp_path)
    first = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_NOW)
    second = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_NOW)
    context = RunContext(
        project_id=default_project(engine), routine_name="nightly", scope_slug="blizzard", mode="dry_run"
    )
    runs.record(first.work_item_id, context)

    chunk = Chunk(
        chunk_id="ch_probe",
        graph_id="gr_1",
        work_refs=[WorkRef(source=first.source, ref=first.ref), WorkRef(source=second.source, ref=second.ref)],
        minted_at=_NOW,
    )

    assert runs.for_chunk(chunk) == context


def test_for_chunk_with_no_work_item_runs_row_is_none(tmp_path: Path) -> None:
    runs, _, engine = _store_and_items(tmp_path)
    item = seed_work_item(hub_store_connections(engine), graph_id="gr_1", author=WorkItemAuthor.user("u_1"), at=_NOW)

    chunk = Chunk(
        chunk_id="ch_probe", graph_id="gr_1", work_refs=[WorkRef(source=item.source, ref=item.ref)], minted_at=_NOW
    )

    assert runs.for_chunk(chunk) is None


def test_for_chunk_with_no_work_refs_is_none(tmp_path: Path) -> None:
    runs, _, _ = _store_and_items(tmp_path)

    chunk = Chunk(chunk_id="ch_probe", graph_id="gr_1", work_refs=[], minted_at=_NOW)

    assert runs.for_chunk(chunk) is None
