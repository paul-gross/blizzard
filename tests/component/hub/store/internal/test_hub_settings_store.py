"""Hub-wide settings against a migrated store."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import (
    capture_statements,
    count_queries,
    explain_query_plan,
    hub_level_connections,
    migrate_to,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid, SettingsRevisionConflict
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry, FieldChange
from winter_fleet.hub.settings.reader import HubSettingsReader
from winter_fleet.hub.store.internal.hub_settings_store import HubSettingsStore
from winter_fleet.hub.store.schema import hub_setting_changes


def test_admin_reads_use_one_query_with_entries_and_paginated_history(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})
    store.apply(Change("edit", sets={"x": 1}), if_match=0, door="api", actor="first")
    store.apply(Change("edit", sets={"y": 2}), if_match=1, door="api", actor="second")

    assert count_queries(engine, store.view) == 1
    snapshot, provenance = store.view()
    assert snapshot.revision == 2
    assert snapshot.entries == {"x": Entry(1), "y": Entry(2)}
    assert provenance["x"][0::2] == (1, "first")
    assert provenance["y"][0::2] == (2, "second")
    assert count_queries(engine, lambda: store.changes(limit=1, before=None)) == 1
    with capture_statements(engine) as statements:
        page, cursor = store.changes(limit=1, before=None)
    statement, parameters = statements[0]
    assert "ORDER BY hub_setting_changes.revision DESC" in statement
    assert "LIMIT" in statement
    assert parameters[0] == 2  # limit + 1
    assert any(row.detail == "SCAN hub_setting_changes" for row in explain_query_plan(engine, statement, parameters))
    assert [row.revision for row in page] == [2]
    assert cursor == 2
    assert count_queries(engine, lambda: store.changes(limit=1, before=cursor)) == 1
    with capture_statements(engine) as statements:
        page, cursor = store.changes(limit=1, before=cursor)
    statement, parameters = statements[0]
    assert any(
        "SEARCH hub_setting_changes USING INTEGER PRIMARY KEY (rowid<?)" in row.detail
        for row in explain_query_plan(engine, statement, parameters)
    )
    assert [row.revision for row in page] == [1]
    assert cursor is None


def test_changes_read_back_as_domain_entries_with_typed_diffs(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(now), lambda _: {})
    store.apply(Change("edit", sets={"x": 1}), if_match=0, door="api", actor="first")
    store.apply(Change("edit", sets={"x": 2}), if_match=1, door="cli", actor="second")
    store.apply(Change("edit", unsets=frozenset({"x"})), if_match=2, door="page", actor="third")

    page, _ = store.changes(limit=10, before=None)

    assert [(c.revision, c.actor, c.door, c.op, c.recorded_at) for c in page] == [
        (3, "third", "page", "edit", now),
        (2, "second", "cli", "edit", now),
        (1, "first", "api", "edit", now),
    ]
    assert page[2].diff == (FieldChange("x", None, Entry(1)),)
    assert page[1].diff == (FieldChange("x", Entry(1), Entry(2)),)
    (unset,) = page[0].diff
    assert unset.old == Entry(2) and unset.new.at_default


def test_write_audit_conflict_and_reader_cache(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})
    reader = HubSettingsReader(store)
    assert reader.snapshot().revision == 0
    assert count_queries(engine, reader.snapshot) == 1
    change = Change("edit", sets={"follow_latest": True})
    store.apply(change, if_match=0, door="api", actor="operator")
    assert reader.snapshot().entries["follow_latest"] == Entry(True)
    assert count_queries(engine, reader.snapshot) == 1
    assert not store.apply(change, if_match=1, door="api", actor="operator")
    with pytest.raises(SettingsRevisionConflict):
        store.apply(change, if_match=0, door="api", actor="operator")
    store.apply(Change("edit", unsets=frozenset({"follow_latest"})), if_match=1, door="api", actor="operator")
    assert reader.snapshot().entries["follow_latest"] == Entry(None, at_default=True)
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(hub_setting_changes)).scalar_one() == 2


def test_invalid_write_leaves_no_changes(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(
        hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {"x": "invalid"}
    )
    with pytest.raises(SettingsInvalid):
        store.apply(Change("edit", sets={"x": 1}), if_match=0, door="api", actor="operator")
    assert store.snapshot().revision == 0
    assert not store.snapshot().entries


def test_failure_during_audit_rolls_back_revision_and_entries(tmp_path: Path) -> None:
    class FailedClock:
        def now(self) -> datetime:
            raise RuntimeError("clock failed")

    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FailedClock(), lambda _: {})
    with pytest.raises(RuntimeError, match="clock failed"):
        store.apply(Change("edit", sets={"x": 1}), if_match=0, door="api", actor="operator")
    assert store.snapshot().revision == 0
    assert not store.snapshot().entries


def test_seed_only_absent_preserves_tombstone_and_atomic_values(tmp_path: Path) -> None:
    from winter_fleet.foundation.flags import FlagRegistry
    from winter_fleet.hub.config_keys import HUB_REGISTRY
    from winter_fleet.hub.settings.footing import HubSettingsFooting, setting_keys

    _, engine = migrate_to(tmp_path, "head")
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    store = HubSettingsStore(
        hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), footing.validate
    )
    file = {"action_pass_seconds": 45, "annotation_interval_seconds": 12, "trusted_proxies": ["127.0.0.1"]}
    store.seed(setting_keys(HUB_REGISTRY), footing.file_view(file))
    first = store.snapshot()
    assert first.entries["action_pass_seconds"] == Entry(45)
    assert "trusted_proxies" not in first.entries
    assert first.revision == 2
    store.apply(Change("edit", unsets=frozenset({"action_pass_seconds"})), if_match=2, door="api", actor="operator")
    store.seed(setting_keys(HUB_REGISTRY), footing.file_view({"action_pass_seconds": 90, "route_token_mode": "warn"}))
    restarted = store.snapshot()
    assert restarted.entries["action_pass_seconds"] == Entry(None, True)
    assert footing.resolve(restarted.entries).action_pass_seconds == 300
    assert restarted.entries["route_token_mode"] == Entry("warn")
    assert restarted.revision == 4


def test_seed_validates_all_missing_file_values_before_first_commit(tmp_path: Path) -> None:
    from winter_fleet.foundation.flags import FlagRegistry
    from winter_fleet.hub.config_keys import HUB_REGISTRY
    from winter_fleet.hub.settings.footing import HubSettingsFooting, setting_keys

    _, engine = migrate_to(tmp_path, "head")
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    store = HubSettingsStore(
        hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), footing.validate
    )
    keys = setting_keys(HUB_REGISTRY)
    with pytest.raises(SettingsInvalid):
        store.seed(keys, footing.file_view({"annotation_interval_seconds": 45, "action_pass_seconds": -1}))
    assert store.snapshot().revision == 0
    assert not store.snapshot().entries
    store.seed(keys, footing.file_view({"annotation_interval_seconds": 60, "action_pass_seconds": 12}))
    assert store.snapshot().entries == {"action_pass_seconds": Entry(12), "annotation_interval_seconds": Entry(60)}
    assert store.revision() == 2


def test_two_writers_one_wins(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})
    barrier = Barrier(2)

    def attempt(value: int) -> str:
        barrier.wait()
        try:
            store.apply(Change("edit", sets={"x": value}), if_match=0, door="api", actor="operator")
        except SettingsRevisionConflict:
            return "conflict"
        return "committed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, (1, 2))) == ["committed", "conflict"]
    assert store.snapshot().revision == 1


def test_cache_miss_uses_snapshot_revision_not_earlier_probe(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})

    class Interleaved:
        def revision(self) -> int:
            revision = store.revision()
            store.apply(Change("edit", sets={"x": 1}), if_match=revision, door="api", actor="operator")
            return revision

        def snapshot(self):
            return store.snapshot()

    result = HubSettingsReader(Interleaved()).snapshot()
    assert result.revision == 1
    assert result.entries["x"] == Entry(1)


def test_nested_snapshot_values_cannot_be_mutated(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})
    store.apply(Change("edit", sets={"x": [{"y": [1]}]}), if_match=0, door="api", actor="operator")
    snapshot = store.snapshot()
    value = snapshot.entries["x"].value
    assert isinstance(value, tuple)
    assert value[0]["y"] == (1,)
    with pytest.raises(TypeError):
        value[0]["y"] = ()


def test_complete_config_validation_refuses_bad_values_and_unknown_keys(tmp_path: Path) -> None:
    from winter_fleet.foundation.flags import FlagRegistry
    from winter_fleet.hub.config_keys import HUB_REGISTRY
    from winter_fleet.hub.settings.footing import HubSettingsFooting

    _, engine = migrate_to(tmp_path, "head")
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), True, HUB_REGISTRY, {})
    store = HubSettingsStore(
        hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), footing.validate
    )
    for sets in (
        {"route_token_mode": "wrong"},
        {"auth.login_throttle.capacity": 0},
        {"action_pass_seconds": 0},
        {"annotation_interval_seconds": -1},
        {"not_a_setting": True},
    ):
        with pytest.raises(SettingsInvalid):
            store.apply(Change("edit", sets=sets), if_match=0, door="api", actor="operator")
    assert store.revision() == 0


def test_a_no_op_change_is_still_refused_when_the_candidate_is_invalid(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))
    HubSettingsStore(hub_level_connections(engine), clock, lambda _: {}).apply(
        Change("edit", sets={"x": 1}), if_match=0, door="api", actor="operator"
    )
    strict = HubSettingsStore(hub_level_connections(engine), clock, lambda _: {"x": "invalid"})
    with pytest.raises(SettingsInvalid):
        strict.apply(Change("edit", sets={"x": 1}), if_match=1, door="api", actor="operator")
    assert strict.revision() == 1


def test_a_document_dry_run_leaves_revision_entries_and_audit_untouched(tmp_path: Path) -> None:
    _, engine = migrate_to(tmp_path, "head")
    store = HubSettingsStore(hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), lambda _: {})
    preview = store.apply_document(Change("edit", sets={"x": 1}), actor="operator", apply_id=None, dry_run=True)
    assert [field.key for field in preview] == ["x"]
    assert store.snapshot().revision == 0 and not store.snapshot().entries
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(hub_setting_changes)).scalar_one() == 0
    store.apply_document(Change("edit", sets={"x": 1}), actor="operator", apply_id="apply_1", dry_run=False)
    assert store.revision() == 1
    with engine.connect() as conn:
        row = conn.execute(sa.select(hub_setting_changes)).one()
    assert (row.door, row.actor, row.apply_id) == ("apply", "operator", "apply_1")


def test_two_concurrent_seeds_yield_one_entry_and_one_revision_per_key(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from winter_fleet.foundation.flags import FlagRegistry
    from winter_fleet.hub.config_keys import HUB_REGISTRY
    from winter_fleet.hub.settings.footing import HubSettingsFooting, setting_keys

    _, engine = migrate_to(tmp_path, "head")
    footing = HubSettingsFooting(tmp_path, None, None, False, FlagRegistry(), False, HUB_REGISTRY, {})
    store = HubSettingsStore(
        hub_level_connections(engine), FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), footing.validate
    )
    file = footing.file_view({"action_pass_seconds": 12, "annotation_interval_seconds": 60})
    barrier = Barrier(2)

    def seed(_: int) -> None:
        barrier.wait(timeout=5)
        store.seed(setting_keys(HUB_REGISTRY), file)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(seed, (1, 2)))
    assert store.snapshot().entries == {"action_pass_seconds": Entry(12), "annotation_interval_seconds": Entry(60)}
    assert store.revision() == 2
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(hub_setting_changes)).scalar_one() == 2
