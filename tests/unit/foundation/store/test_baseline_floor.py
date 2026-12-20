"""An absorbed revision is distinct from an unknown newer revision."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from alembic.util import CommandError

from tests.support.baseline_floor_trees import make_tree
from winter_fleet.foundation.store.migrations import MigrationRunner, RevisionMismatchError, StoreBelowFloorError
from winter_fleet.hub.store import MIGRATIONS_DIR as HUB_MIGRATIONS_DIR
from winter_fleet.runner.store import MIGRATIONS_DIR


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return make_tree(tmp_path)


def _store(path: Path, revision: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(255) NOT NULL PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        conn.execute("CREATE TABLE facts (value TEXT)")
        conn.execute("INSERT INTO facts VALUES ('held')")


def _snapshot(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return list(conn.iterdump())


def _journal_mode(path: Path) -> str:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]


def test_absorbed_revision_refuses_before_upgrade_changes_store(tree: Path, tmp_path: Path) -> None:
    store = tmp_path / "store.db"
    _store(store, "old_rev")
    runner = MigrationRunner(tree, f"sqlite:///{store}")
    assert runner.baseline_floor == "v0.2.0"
    assert runner.absorbed == frozenset({"old_rev"})
    before = _snapshot(store)
    physical = store.read_bytes()
    assert _journal_mode(store) == "delete"

    for action in (
        lambda: runner.upgrade(),
        lambda: runner.downgrade("base"),
        lambda: runner.check_current(store="runner", remedy="migrate"),
    ):
        with pytest.raises(StoreBelowFloorError) as caught:
            action()
        assert str(store) in str(caught.value)
        assert "old_rev" in str(caught.value)
        assert "v0.2.0" in str(caught.value)
        assert _snapshot(store) == before
        assert _journal_mode(store) == "delete"
        assert store.read_bytes() == physical
        assert not store.with_name(store.name + "-wal").exists()


def test_absorbed_revision_among_multiple_heads_is_refused(tree: Path, tmp_path: Path) -> None:
    store = tmp_path / "store.db"
    _store(store, "old_rev")
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("INSERT INTO alembic_version VALUES ('base_rev')")
    runner = MigrationRunner(tree, f"sqlite:///{store}")
    with pytest.raises(StoreBelowFloorError, match="old_rev"):
        runner.upgrade()


def test_floor_error_never_discloses_database_credentials(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = MigrationRunner(tree, "postgresql://operator:secret-password@db.example:5432/records?sslmode=require")

    def _old_revision(self: MigrationRunner) -> str:
        return "old_rev"

    monkeypatch.setattr(MigrationRunner, "current_revision", _old_revision)
    for action in (
        lambda: runner.upgrade(),
        lambda: runner.downgrade("base"),
        lambda: runner.check_current(store="hub", remedy="migrate"),
    ):
        with pytest.raises(StoreBelowFloorError) as caught:
            action()
        assert "records" in str(caught.value)
        assert "db.example" in str(caught.value)
        assert "secret-password" not in str(caught.value)
        assert "operator" not in str(caught.value)
        assert "sslmode" not in str(caught.value)


def test_known_and_unknown_revisions_keep_their_paths(tree: Path, tmp_path: Path) -> None:
    known = tmp_path / "known.db"
    _store(known, "base_rev")
    runner = MigrationRunner(tree, f"sqlite:///{known}")
    with pytest.raises(RevisionMismatchError):
        runner.check_current(store="runner", remedy="migrate")
    runner.upgrade()
    assert runner.current_revision() == "next_rev"

    unknown = tmp_path / "unknown.db"
    _store(unknown, "future_rev")
    runner = MigrationRunner(tree, f"sqlite:///{unknown}")
    before = _snapshot(unknown)
    with pytest.raises(RevisionMismatchError):
        runner.check_current(store="runner", remedy="migrate")
    with pytest.raises(CommandError):
        runner.upgrade()
    assert _snapshot(unknown) == before


@pytest.mark.parametrize("scripts", [MIGRATIONS_DIR, HUB_MIGRATIONS_DIR])
def test_shipped_trees_hold_a_consistent_baseline_declaration(scripts: Path, tmp_path: Path) -> None:
    """Holds for a tree before and after a fold: the declaration is whole, and the tree has one base."""
    runner = MigrationRunner(scripts, f"sqlite:///{tmp_path / 'store.db'}")
    script = ScriptDirectory(str(scripts))
    assert (runner.baseline_floor is None) == (runner.absorbed == frozenset())
    assert runner.absorbed.isdisjoint({step.revision for step in script.walk_revisions()})
    (base,) = script.get_bases()
    assert script.get_revision(base).down_revision is None
