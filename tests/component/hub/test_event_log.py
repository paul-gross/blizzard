"""The hub's own event log: its occurrences land in ``hub_event_log`` alone, never in a tenant's ``event_log`` or feed —
written by the hub's start, its migration, and its exports, and read newest-of-a-kind by the exports' latches."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

from blizzard import __version__
from blizzard.foundation.clock import FixedClock
from blizzard.foundation.event_log import EVENT_LOG_SEVERITY, EventLogSeverity, narrow_event_log_kind
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.foundation.trace_export.settings import TracingSettings
from blizzard.hub import app as hub_app
from blizzard.hub import process_root
from blizzard.hub import runtime as hub_runtime
from blizzard.hub.cli import local_root
from blizzard.hub.domain.observability.hub_events import HubEvent, HubEventLogService
from blizzard.hub.secrets import ENV_SECRET_KEY
from blizzard.hub.store import schema
from tests.support.config_inputs import (
    build_hosted_hub_app,
    hosted_engine,
    hub_local_inputs,
    init_hub,
    load_hub_config,
    migrate_hub,
)
from tests.support.hub_event_rows import (
    hub_event_detail,
    hub_event_kinds,
    hub_event_log_of,
    hub_event_rows,
    hub_events_of,
)
from tests.support.scaffolding import build_hub, hub_scoped

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _tenant_event_kinds(engine: sa.Engine) -> list[str]:
    with engine.connect() as conn:
        return list(conn.execute(hub_scoped(sa.select(schema.event_log.c.kind))).scalars())


def test_a_hub_occurrence_lands_in_the_hub_log_with_its_kinds_severity_and_reaches_no_tenant(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    row_id = hub_event_log_of(hub.engine).record(
        kind="egress-write-failed", message="failed", detail={"cause": "disk"}, at=_T0
    )

    [row] = hub_event_rows(hub.engine)
    assert (row.id, row.kind, row.severity, row.message) == (row_id, "egress-write-failed", "warning", "failed")
    assert hub_event_detail(row) == {"cause": "disk"}
    assert _tenant_event_kinds(hub.engine) == []
    resp = hub.client.get("/api/events")
    assert resp.status_code == 200, resp.text
    assert "egress-write-failed" not in resp.text


def test_the_newest_read_takes_the_newest_of_its_kinds_only(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    log = hub_event_log_of(hub.engine)
    events = hub_events_of(hub.engine)
    assert events.newest(("trace-export-failed",)) is None

    log.record(kind="trace-export-failed", message="first", detail=None, at=_T0)
    log.record(kind="trace-export-recovered", message="back", detail=None, at=_T0 + timedelta(seconds=1))
    log.record(kind="hub-started", message="started", detail=None, at=_T0 + timedelta(seconds=2))

    assert events.newest(("trace-export-failed",)) == HubEvent("trace-export-failed", _T0, "first")
    latch = events.newest(("trace-export-failed", "trace-export-recovered"))
    assert latch is not None and latch.kind == "trace-export-recovered"


def test_of_two_kinds_recorded_at_one_instant_the_later_row_is_the_newest(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    log = hub_event_log_of(hub.engine)
    log.record(kind="egress-write-recovered", message="back", detail=None, at=_T0)
    log.record(kind="egress-write-failed", message="again", detail=None, at=_T0)

    newest = hub_events_of(hub.engine).newest(("egress-write-recovered", "egress-write-failed"))

    assert newest is not None and newest.kind == "egress-write-failed"


def test_a_rejected_tracing_setting_is_announced_in_the_hub_log_not_the_tenants(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    hub_app.announce_rejected_tracing(
        TracingSettings(state="rejected", setting="OTEL_EXPORTER_OTLP_PROTOCOL", value="grpc"),
        hub.resolve_hub(HubEventLogService),
        hub.clock,
    )

    assert hub_event_kinds(hub.engine) == ["trace-config-rejected"]
    assert _tenant_event_kinds(hub.engine) == []


def test_each_hosted_start_records_one_hub_started_naming_the_version_and_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_SECRET_KEY, raising=False)
    config = init_hub(tmp_path / "hub")
    head = hub_runtime.migration_runner(config).script_head()

    for _ in range(2):
        app = build_hosted_hub_app(load_hub_config(config.root))
        hosted_engine(app).dispose()

    engine = create_engine_from_url(config.db_url)
    try:
        started = hub_event_rows(engine, "hub-started")
        assert [hub_event_detail(row) for row in started] == [{"version": __version__, "revision": head}] * 2
        assert {row.severity for row in started} == {"info"}
        assert _tenant_event_kinds(engine) == []
    finally:
        engine.dispose()


def test_an_init_of_a_fresh_store_records_one_hub_migrated_from_none(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    head = hub_runtime.migration_runner(config).script_head()

    engine = create_engine_from_url(config.db_url)
    try:
        [migrated] = hub_event_rows(engine, "hub-migrated")
        assert hub_event_detail(migrated) == {"from": None, "to": head}
        assert migrated.message == f"hub store migrated from revision none to {head}"
    finally:
        engine.dispose()


def test_an_init_over_a_store_at_head_and_a_migrate_with_nothing_to_apply_add_no_row(tmp_path: Path) -> None:
    config = init_hub(tmp_path)

    init_hub(tmp_path)
    migrate_hub(tmp_path)

    engine = create_engine_from_url(config.db_url)
    try:
        assert len(hub_event_rows(engine, "hub-migrated")) == 1
    finally:
        engine.dispose()


def test_an_init_over_an_older_store_records_the_revisions_it_moved_between(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    runner = hub_runtime.migration_runner(config)
    head = runner.script_head()
    runner.downgrade("20261018_1200_project_color")

    init_hub(tmp_path)

    engine = create_engine_from_url(config.db_url)
    try:
        details = [hub_event_detail(row) for row in hub_event_rows(engine, "hub-migrated")]
        assert {"from": "20261018_1200_project_color", "to": head} in details
        assert len(details) == 2
    finally:
        engine.dispose()


def test_a_migrate_from_an_older_store_records_the_revisions_it_moved_between(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    runner = hub_runtime.migration_runner(config)
    head = runner.script_head()
    runner.downgrade("20261018_1200_project_color")

    migrate_hub(tmp_path)

    engine = create_engine_from_url(config.db_url)
    try:
        migrated = hub_event_rows(engine, "hub-migrated")[-1]
        assert hub_event_detail(migrated) == {"from": "20261018_1200_project_color", "to": head}
        assert migrated.message == f"hub store migrated from revision 20261018_1200_project_color to {head}"
    finally:
        engine.dispose()


def test_a_downgrade_records_the_revisions_it_moved_between(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    head = hub_runtime.migration_runner(config).script_head()

    migrate_hub(tmp_path, down="20261018_1200_project_color")

    engine = create_engine_from_url(config.db_url)
    try:
        details = [hub_event_detail(row) for row in hub_event_rows(engine, "hub-migrated")]
        assert {"from": head, "to": "20261018_1200_project_color"} in details
    finally:
        engine.dispose()


def test_a_downgrade_below_the_hub_log_records_nothing_and_exits_cleanly(tmp_path: Path) -> None:
    config = init_hub(tmp_path)

    migrate_hub(tmp_path, down="base")
    migrate_hub(tmp_path, down="base")

    assert hub_runtime.migration_runner(config).current_revision() is None


def test_a_credential_check_is_a_tenant_event_kind_recorded_at_info() -> None:
    assert narrow_event_log_kind("credential-check") == "credential-check"
    assert EVENT_LOG_SEVERITY["credential-check"] is EventLogSeverity.INFO


class _RecordedEngine:
    def __init__(self, order: list[str]) -> None:
        self._order = order

    def dispose(self) -> None:
        self._order.append("engine disposed")


def _store_of(order: list[str]) -> Callable[[str], tuple[_RecordedEngine, object]]:
    def open_store(_url: str) -> tuple[_RecordedEngine, object]:
        return _RecordedEngine(order), object()

    return open_store


class _FailingResolver:
    def get(self, _key: object) -> object:
        raise RuntimeError("the event log could not be resolved")


class _RecordedProcess:
    def __init__(self, order: list[str]) -> None:
        self._order = order
        self.resolver = _FailingResolver()

    def close(self) -> None:
        self._order.append("process closed")


def test_the_opener_closes_its_process_before_disposing_its_engine_when_construction_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path)
    order: list[str] = []
    monkeypatch.setattr(local_root, "open_hub_store", _store_of(order))

    def open_root(*_args: object, **_kwargs: object) -> _RecordedProcess:
        return _RecordedProcess(order)

    monkeypatch.setattr(process_root, "open_store_backed", open_root)
    open_event_log = local_root.event_log_opener(hub_local_inputs({}, clock=FixedClock(_T0)))

    with pytest.raises(RuntimeError, match="could not be resolved"), open_event_log(config):
        pass

    assert order == ["process closed", "engine disposed"]


def test_the_opener_disposes_its_engine_when_its_root_fails_to_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path)
    order: list[str] = []

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("the root could not be opened")

    monkeypatch.setattr(local_root, "open_hub_store", _store_of(order))
    monkeypatch.setattr(process_root, "open_store_backed", refuse)
    open_event_log = local_root.event_log_opener(hub_local_inputs({}, clock=FixedClock(_T0)))

    with pytest.raises(RuntimeError, match="could not be opened"), open_event_log(config):
        pass

    assert order == ["engine disposed"]
