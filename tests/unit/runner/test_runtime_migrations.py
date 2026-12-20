"""The host runtime's init, migrate, downgrade and store reset go through the migration runner it was handed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from tests.support.config_inputs import host_runtime_of, selector_over
from winter_fleet.foundation.store.migrations import MigrationRunner


@dataclass(frozen=True)
class _RecordingRunner(MigrationRunner):
    calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def upgrade(self, revision: str = "head") -> None:
        self.calls.append(("upgrade", revision))

    def downgrade(self, revision: str) -> None:
        self.calls.append(("downgrade", revision))


def test_init_upgrade_downgrade_and_reset_reach_the_injected_migration_runner(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    urls: list[str] = []

    def migrations(url: str) -> MigrationRunner:
        urls.append(url)
        return _RecordingRunner(script_location=tmp_path, url=url, calls=calls)

    runtime = host_runtime_of(tmp_path, migrations=migrations)

    config = runtime.init(selector_over())
    runtime.migrate()
    runtime.migrate(down="base")
    runtime.reset_store(now=datetime(2026, 11, 1, tzinfo=UTC))

    assert calls == [("upgrade", "head"), ("upgrade", "head"), ("downgrade", "base"), ("upgrade", "head")]
    assert set(urls) == {config.db_url}
