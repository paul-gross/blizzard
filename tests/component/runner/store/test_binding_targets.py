"""The repository targets a binding's environment was prepared at (component tier): recorded with the binding, read back
for the chunk's newest held binding, and gone once that binding is released."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from winter_fleet.runner.environments.provider import AcquiredEnvironment, WorktreeTarget
from winter_fleet.runner.store.internal.environment_store import EnvironmentStore

_T0 = datetime(2026, 11, 11, 12, 0, 0, tzinfo=UTC)


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _target(repo: str, branch: str, *, inherited: bool = False) -> WorktreeTarget:
    return WorktreeTarget(f"repo_{repo}", repo, "acme", repo, branch, inherited=inherited)


def _bind(store: SqlAlchemyRunnerStore, environment_id: str, targets: list[WorktreeTarget], *, at: int) -> None:
    store.record_binding(
        chunk_id="ch_1",
        environment_id=environment_id,
        workdir=f"/ws/{environment_id}",
        bound_at=_T0 + timedelta(seconds=at),
        workspace_id="ws",
        project_id="p",
        targets=targets,
    )


def test_batch_binding_rolls_back_all_bindings_and_targets_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    original = EnvironmentStore._insert_binding  # pyright: ignore[reportPrivateUsage]
    calls = 0

    def fail_second(
        self: EnvironmentStore,
        conn: Any,
        chunk_id: str,
        environment: AcquiredEnvironment,
        bound_at: datetime,
        workspace_id: str | None,
        project_id: str | None,
        targets: Sequence[WorktreeTarget],
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected failure")
        original(self, conn, chunk_id, environment, bound_at, workspace_id, project_id, targets)

    monkeypatch.setattr(EnvironmentStore, "_insert_binding", fail_second)
    with pytest.raises(RuntimeError, match="injected failure"):
        store.record_bindings(
            chunk_id="ch_1",
            environments=[AcquiredEnvironment("e1", "/ws/e1"), AcquiredEnvironment("e2", "/ws/e2")],
            bound_at=_T0,
            targets=[_target("api", "main")],
        )
    assert store.bindings_for_chunk("ch_1") == []
    assert store.held_targets("ch_1") == ()
    with closing(sqlite3.connect(tmp_path / "runner.db")) as db:
        assert db.execute("SELECT count(*) FROM binding_targets").fetchone() == (0,)


def test_batch_binding_persists_targets_for_every_environment(tmp_path: Path) -> None:
    store = _store(tmp_path)
    target = _target("api", "main")
    store.record_bindings(
        chunk_id="ch_1",
        environments=[AcquiredEnvironment("e1", "/ws/e1"), AcquiredEnvironment("e2", "/ws/e2")],
        bound_at=_T0,
        targets=[target],
    )
    assert {b.environment_id for b in store.bindings_for_chunk("ch_1")} == {"e1", "e2"}
    with closing(sqlite3.connect(tmp_path / "runner.db")) as db:
        assert db.execute("SELECT count(*) FROM binding_targets").fetchone() == (2,)


def test_a_binding_reads_back_the_targets_it_was_prepared_at_by_slug(tmp_path: Path) -> None:
    store = _store(tmp_path)
    web, api = _target("web", "main", inherited=True), _target("api", "rust-rewrite")

    _bind(store, "e1", [web, api], at=0)

    assert store.held_targets("ch_1") == (api, web)


def test_held_targets_retain_history_even_when_unrecognized(tmp_path: Path) -> None:
    store = _store(tmp_path)
    target = WorktreeTarget("repo_api", "api", "acme", "api", "main", False, history="future-rule")
    _bind(store, "e1", [target], at=0)
    assert store.held_targets("ch_1") == (target,)


def test_the_newest_held_binding_answers_and_a_released_one_answers_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _bind(store, "e1", [_target("api", "rust-rewrite")], at=0)
    store.record_release(chunk_id="ch_1", environment_id="e1", released_at=_T0 + timedelta(seconds=1))
    released = store.held_targets("ch_1")
    _bind(store, "e2", [_target("api", "master", inherited=True)], at=2)

    assert released == ()
    assert store.held_targets("ch_1") == (_target("api", "master", inherited=True),)


def test_a_binding_recorded_with_no_targets_reads_none(tmp_path: Path) -> None:
    store = _store(tmp_path)

    _bind(store, "e1", [], at=0)

    assert store.held_targets("ch_1") == ()
