"""Delivery captures an eligible retired repository's history durably."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from blizzard.foundation.repository_history import RepositoryHistory
from blizzard.hub.domain.actions.visit import Visit
from blizzard.hub.domain.config.authoring import ConfigAuthoring
from blizzard.hub.domain.config.repositories import IReadRepositoryRecordRepository, RepositoryEdit, RepositoryId
from blizzard.hub.domain.kernel.transactions import LockedTransaction
from blizzard.hub.domain.projects.targets import BranchTarget, ChunkTargetCapture
from blizzard.hub.store import schema as s
from tests.component.hub.delivery.test_flow_turn import _forget_targets, _World  # pyright: ignore[reportPrivateUsage]
from tests.support.scaffolding import OP, hub_scoped


def test_first_delivery_captures_retired_history_across_polls_and_edits(tmp_path: Path) -> None:
    world = _World(tmp_path)
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    _forget_targets(world, chunk_id)
    records = world.hub.default_adapter(IReadRepositoryRecordRepository)
    authoring = world.hub.default_adapter(ConfigAuthoring)
    record = records.list_all(include_retired=False)[0]
    record = authoring.edit_repository(record, RepositoryEdit(history=RepositoryHistory.LINEAR), OP)
    world.hub.clock.advance(timedelta(seconds=1))
    authoring.retire_repository(record, OP)

    world.tick()

    with world.hub.engine.begin() as conn:
        captured = conn.execute(
            hub_scoped(
                select(s.chunk_repository_targets.c.history).where(s.chunk_repository_targets.c.chunk_id == chunk_id)
            )
        ).scalar_one()
        conn.execute(
            hub_scoped(
                update(s.repositories)
                .where(s.repositories.c.repository_id == record.repository_id)
                .values(history="any")
            )
        )
    assert captured == "linear"
    world.hub.clock.advance(timedelta(seconds=31))
    world.tick()
    assert [visit.resolution.targets[0].history for visit in visits] == ["linear", "linear"]


def test_concurrent_capture_of_different_history_retries_before_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    visits: list[Visit] = []
    world.hooked.hook = visits.append
    chunk_id = world.at_step("test.hooked")
    _forget_targets(world, chunk_id)
    records = world.hub.default_adapter(IReadRepositoryRecordRepository)
    authoring = world.hub.default_adapter(ConfigAuthoring)
    record = records.list_all(include_retired=False)[0]
    record = authoring.edit_repository(record, RepositoryEdit(history=RepositoryHistory.LINEAR), OP)
    world.hub.clock.advance(timedelta(seconds=1))
    authoring.retire_repository(record, OP)
    original = ChunkTargetCapture.capture
    attempts: list[str] = []

    def capture(
        self: ChunkTargetCapture,
        chunk_id: str,
        targets: Iterable[BranchTarget],
        *,
        at: datetime,
        transaction: LockedTransaction,
    ) -> dict[RepositoryId, BranchTarget]:
        used = list(targets)
        attempts.append(used[0].history)
        if len(attempts) == 1:
            original(self, chunk_id, [replace(used[0], history="single-commit")], at=at, transaction=transaction)
        return original(self, chunk_id, used, at=at, transaction=transaction)

    monkeypatch.setattr(ChunkTargetCapture, "capture", capture)
    world.tick()
    world.hub.flow_driver.wake()
    world.tick()

    assert attempts[:2] == ["linear", "single-commit"]
    assert [visit.resolution.targets[0].history for visit in visits] == ["single-commit"]
