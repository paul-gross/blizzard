"""A first write that loses its unique key to a competing writer settles on the key instead of raising.

Each test injects the competing row on the writer's own connection after its miss and before its insert savepoint, so
the real duplicate insert raises and rolls back only that savepoint, and the unit goes on to commit."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.engine import Engine

from tests.support.runner_fakes import FIXTURE_RUNNER_ID, SqlAlchemyRunnerStore, make_store, runner_store_errors
from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.lifecycle.artifacts import PinnedGraphArtifact
from winter_fleet.runner.store.internal.host_graph_artifact_store import GraphArtifactStore
from winter_fleet.runner.store.internal.host_workspace_prompt_store import WorkspacePromptStore
from winter_fleet.runner.store.internal.token_store import replace_lease_token
from winter_fleet.runner.store.schema import lease_tokens, route_tokens, workspace_prompt

_AT = datetime(2026, 1, 1, tzinfo=UTC)
_LATER = datetime(2026, 1, 2, tzinfo=UTC)


@contextmanager
def _competing_row_before_savepoint(engine: Engine, sql: str, params: tuple[Any, ...]) -> Generator[list[str]]:
    """Run ``sql`` once on the connection about to open its first savepoint, just before it does; answer the
    statements the engine ran afterwards, so a test can see the savepoint roll back."""
    seen: list[str] = []
    injected: list[bool] = []

    def before(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("SAVEPOINT") and not injected:
            injected.append(True)
            conn.connection.dbapi_connection.cursor().execute(sql, params)
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", before)


def _store(tmp_path: Path) -> tuple[SqlAlchemyRunnerStore, Engine]:
    """A migrated runner store over a fresh file, and the engine it writes through."""
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    make_store(url)
    engine = create_engine_from_url(url)
    return SqlAlchemyRunnerStore(engine, runner_store_errors(), FIXTURE_RUNNER_ID), engine


def _rolled_back_to_savepoint(seen: list[str]) -> bool:
    return any(s.startswith("ROLLBACK TO SAVEPOINT") for s in seen)


def test_graph_artifacts_losing_the_key_keep_the_competing_row(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    artifacts = GraphArtifactStore(store.connections)
    mine = [PinnedGraphArtifact(name="plan", ordinal=0, kind=ArtifactKind.ASSET, content="mine")]

    with _competing_row_before_savepoint(
        engine,
        "INSERT INTO graph_artifacts (graph_id, name, ordinal, kind, content, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("gr_1", "plan", 0, "asset", "theirs", _AT.isoformat()),
    ) as seen:
        artifacts.record_graph_artifacts(graph_id="gr_1", artifacts=mine, recorded_at=_LATER)

    assert _rolled_back_to_savepoint(seen)
    assert [a.content for a in artifacts.graph_artifacts_for_graph("gr_1")] == ["theirs"]


def test_a_lease_token_losing_the_first_insert_takes_the_retrying_writers_token(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    connections = store.connections

    with (
        _competing_row_before_savepoint(
            engine,
            "INSERT INTO lease_tokens (lease_id, token_hash, minted_at, runner_id) VALUES (?, ?, ?, ?)",
            ("ls_1", "theirs", _AT.isoformat(), FIXTURE_RUNNER_ID),
        ) as seen,
        connections.begin() as conn,
    ):
        replace_lease_token(connections, conn, "ls_1", token_hash="mine", minted_at=_LATER)
        conn.execute(connections.insert(route_tokens).values(chunk_id="ch_1", token="t", acquired_at=_LATER))

    assert _rolled_back_to_savepoint(seen)
    assert store.lease_token_hash("ls_1") == "mine"
    assert store.lease_for_token_hash("theirs") is None
    assert store.route_token("ch_1") == "t"


def test_a_lease_token_re_mint_replaces_the_prior_token(tmp_path: Path) -> None:
    store, _engine = _store(tmp_path)
    store.record_lease_token("ls_1", "first", _AT)
    store.record_lease_token("ls_1", "second", _LATER)

    assert store.lease_token_hash("ls_1") == "second"
    assert store.lease_for_token_hash("first") is None
    with store.connections.read_transaction() as conn:
        minted = select(lease_tokens.c.minted_at).where(lease_tokens.c.runner_id == FIXTURE_RUNNER_ID)
        assert conn.execute(minted).scalars().all() == [_LATER]


def test_a_workspace_prompt_losing_the_first_insert_takes_the_retrying_writers_prompt(tmp_path: Path) -> None:
    store, engine = _store(tmp_path)
    prompts = WorkspacePromptStore(store.connections)

    with _competing_row_before_savepoint(
        engine,
        "INSERT INTO workspace_prompt (workspace_id, prompt, updated_at) VALUES (?, ?, ?)",
        ("ws_1", "theirs", _AT.isoformat()),
    ) as seen:
        prompts.set_workspace_prompt("ws_1", prompt="mine", at=_LATER)

    assert _rolled_back_to_savepoint(seen)
    assert prompts.workspace_prompt_override("ws_1") == "mine"
    with store.connections.read_transaction() as conn:
        assert conn.execute(select(workspace_prompt.c.updated_at)).scalars().all() == [_LATER]


def test_a_workspace_prompt_set_twice_keeps_one_row_with_the_last_prompt(tmp_path: Path) -> None:
    store, _engine = _store(tmp_path)
    prompts = WorkspacePromptStore(store.connections)
    prompts.set_workspace_prompt("ws_1", prompt="first", at=_AT)
    prompts.set_workspace_prompt("ws_1", prompt="second", at=_LATER)

    assert prompts.workspace_prompt_override("ws_1") == "second"
    with store.connections.read_transaction() as conn:
        assert len(conn.execute(select(workspace_prompt)).all()) == 1
