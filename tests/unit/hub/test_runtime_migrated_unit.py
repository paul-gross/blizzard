""":meth:`Runtime.init` and :meth:`Runtime.migrate` record ``hub-migrated`` through the event-log opener it was handed — it opens neither an
engine nor a core itself — stamped from the runtime's clock."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from tests.support.config_inputs import FLAG_REGISTRY, STRICT, hub_migration_runner, init_hub
from winter_fleet.foundation.clock import FixedClock, IClock
from winter_fleet.foundation.event_log import EventLogSeverity
from winter_fleet.foundation.store.migrations import MigrationConnectionError, MigrationRunner
from winter_fleet.hub import runtime as hub_runtime
from winter_fleet.hub.config import ConfigError, HubConfig
from winter_fleet.hub.domain.observability.hub_events import (
    HubEvent,
    HubEventEntry,
    HubEventKind,
    HubEventLogService,
)
from winter_fleet.hub.store import MIGRATIONS_DIR

_AT = datetime(2026, 3, 4, 5, 6, tzinfo=UTC)


@dataclass
class _AppendedRow:
    severity: EventLogSeverity
    kind: HubEventKind
    message: str
    detail: Mapping[str, object] | None
    at: datetime


@dataclass
class _FakeEvents:
    rows: list[_AppendedRow] = field(default_factory=list[_AppendedRow])

    def recent(self, limit: int) -> list[HubEventEntry]:
        raise AssertionError("the runtime only appends to the hub event log")

    def newest(self, kinds: Sequence[HubEventKind]) -> HubEvent | None:
        raise AssertionError("the runtime only appends to the hub event log")

    def append(
        self,
        *,
        severity: EventLogSeverity,
        kind: HubEventKind,
        message: str,
        detail: Mapping[str, object] | None,
        at: datetime,
    ) -> int:
        self.rows.append(_AppendedRow(severity, kind, message, detail, at))
        return len(self.rows)


@dataclass
class _FakeOpener:
    events: _FakeEvents = field(default_factory=_FakeEvents)
    opened: int = 0
    closed: int = 0

    @contextmanager
    def __call__(self, config: HubConfig) -> Generator[HubEventLogService]:
        self.opened += 1
        try:
            yield HubEventLogService(events=self.events)
        finally:
            self.closed += 1


def _runtime(root: Path, opener: _FakeOpener) -> hub_runtime.Runtime:
    return hub_runtime.Runtime(
        root,
        FixedClock(_AT),
        environ={},
        open_event_log=opener,
        stored_setting_keys=lambda _config: (),
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
    )


class _UpgradeFailingRunner(MigrationRunner):
    """Reads the store's revision for real; its upgrade fails to reach the store."""

    def upgrade(self, revision: str = "head") -> None:
        raise MigrationConnectionError("unable to open database file") from OperationalError(
            "upgrade", None, Exception("unable to open database file")
        )


def _upgrade_failing_runner(config: HubConfig, clock: IClock) -> MigrationRunner:
    return _UpgradeFailingRunner(script_location=MIGRATIONS_DIR, url=config.db_url, clock=clock)


def test_an_init_whose_upgrade_fails_refuses_naming_the_upgrade_not_the_open(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    runtime = hub_runtime.Runtime(
        tmp_path,
        FixedClock(_AT),
        environ={},
        open_event_log=_FakeOpener(),
        stored_setting_keys=lambda _config: (),
        migration_runner=_upgrade_failing_runner,
        flag_registry=FLAG_REGISTRY,
        strict=STRICT,
    )

    with pytest.raises(ConfigError) as refused:
        runtime.init()

    assert f"the upgrade of the hub store at {config.db_url} failed" in str(refused.value)
    assert "cannot open" not in str(refused.value)


def test_a_migrate_that_moved_the_revision_records_one_hub_migrated_at_the_clocks_instant(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    runner = hub_migration_runner(config)
    head = runner.script_head()
    runner.downgrade("20261101_0900_turn_page")
    opener = _FakeOpener()

    _runtime(tmp_path, opener).migrate()

    [row] = opener.events.rows
    assert (row.kind, row.at, row.detail) == (
        "hub-migrated",
        _AT,
        {"from": "20261101_0900_turn_page", "to": head},
    )
    assert (opener.opened, opener.closed) == (1, 1)


def test_a_migrate_with_nothing_to_apply_opens_no_event_log(tmp_path: Path) -> None:
    init_hub(tmp_path)
    opener = _FakeOpener()

    _runtime(tmp_path, opener).migrate()

    assert opener.events.rows == []
    assert opener.opened == 0


def test_a_downgrade_records_one_hub_migrated_into_the_target_revisions_log(tmp_path: Path) -> None:
    config = init_hub(tmp_path)
    head = hub_migration_runner(config).script_head()
    opener = _FakeOpener()

    _runtime(tmp_path, opener).migrate(down="20261101_0900_turn_page")

    [row] = opener.events.rows
    assert (row.kind, row.detail) == ("hub-migrated", {"from": head, "to": "20261101_0900_turn_page"})
    assert (opener.opened, opener.closed) == (1, 1)


def test_a_downgrade_below_the_hub_log_never_opens_it(tmp_path: Path) -> None:
    init_hub(tmp_path)
    opener = _FakeOpener()

    _runtime(tmp_path, opener).migrate(down="base")
    _runtime(tmp_path, opener).migrate(down="base")

    assert opener.events.rows == []
    assert opener.opened == 0


def test_an_init_of_a_fresh_store_records_one_hub_migrated_from_none(tmp_path: Path) -> None:
    opener = _FakeOpener()

    _runtime(tmp_path, opener).init()

    [row] = opener.events.rows
    assert (row.kind, row.at, (row.detail or {})["from"]) == ("hub-migrated", _AT, None)


def test_an_init_over_a_store_at_head_opens_no_event_log(tmp_path: Path) -> None:
    init_hub(tmp_path)
    opener = _FakeOpener()

    _runtime(tmp_path, opener).init()

    assert opener.opened == 0
