"""Re-enrolling a runner rotates its token: the replaced token is recorded revoked and refused,
rather than merely failing to resolve."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy.exc import OperationalError

from tests.support.scaffolding import HubHarness, build_hub, hub_store_connections, migrated_hub_at, runner_token
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.tokens import TokenHash
from winter_fleet.hub.domain.runners.registration import (
    IReadRunnerRegistry,
    IWriteRunnerRegistry,
    RunnerAddition,
    TokenRotation,
)
from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore, locked_token_hash


def _enroll(hub: HubHarness) -> str:
    resp = hub.client.post("/api/runners/runner-a/enrollments")
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _revoked(hub: HubHarness, token: str) -> bool:
    return hub.resolve_hub(HubScopedReads).credentials.revoked_token_runner(TokenHash(token).hex) is not None


def test_a_first_enrollment_revokes_the_token_minted_with_the_runner(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/fleet/runners", json={"runner_id": "runner-a", "workspace_id": "ws-a"}).is_success

    token = _enroll(hub)

    assert _revoked(hub, runner_token("runner-a"))
    assert not _revoked(hub, token)


def test_a_rotated_out_token_is_revoked_and_refused(tmp_path: Path) -> None:
    seed = build_hub(tmp_path)
    assert seed.client.post("/api/fleet/runners", json={"runner_id": "runner-a", "workspace_id": "ws-a"}).is_success
    old = _enroll(seed)
    new = _enroll(seed)
    hub = build_hub(tmp_path)

    assert _revoked(hub, old)
    assert not _revoked(hub, new)
    assert hub.client.get("/api/fleet/queue/peek", headers=_bearer(old)).status_code == 401
    assert hub.client.get("/api/fleet/queue/peek", headers=_bearer(new)).status_code == 200


def test_a_guarded_token_read_holds_the_writer_lock_until_its_transaction_ends(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    connections = hub_store_connections(engine)
    store = RunnerRegistryStore(connections)
    now = datetime(2026, 7, 16, tzinfo=UTC)
    store.add(RunnerAddition(runner_id="runner-a", name="a", token_hash="old", at=now, by="op"))

    with connections.read("winner") as winner, connections.read("loser") as loser:
        assert locked_token_hash(winner, "runner-a") == "old"
        loser.exec_driver_sql("PRAGMA busy_timeout=0")
        with pytest.raises(OperationalError, match="locked"):
            locked_token_hash(loser, "runner-a")
        loser.rollback()
        winner.commit()

    with connections.read("late") as late:
        assert locked_token_hash(late, "runner-a") == "old"


def test_every_token_three_enrollments_mint_is_current_or_revoked(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/fleet/runners", json={"runner_id": "runner-a", "workspace_id": "ws-a"}).is_success

    *rotated_out, current = [_enroll(hub) for _ in range(3)]

    assert all(_revoked(hub, t) for t in rotated_out)
    assert not _revoked(hub, current)


def test_competing_rotations_on_one_lifecycle_leave_one_current_token_and_revoke_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    assert hub.client.post("/api/fleet/runners", json={"runner_id": "runner-a", "workspace_id": "ws-a"}).is_success
    registry = cast(IWriteRunnerRegistry, hub.default_adapter(IReadRunnerRegistry))
    original = registry.rotate_token
    minted: list[str] = []
    second: list[threading.Thread] = []
    armed = [True]

    def enroll_second() -> None:
        minted.append(_enroll(hub))

    def rotate_with_a_competitor(rotation: TokenRotation) -> int | None:
        if armed:
            armed.clear()
            # Admitted and minted before this write lands; it contends for the same tenant-row lock.
            thread = threading.Thread(target=enroll_second)
            second.append(thread)
            thread.start()
        return original(rotation)

    monkeypatch.setattr(registry, "rotate_token", rotate_with_a_competitor)

    minted.append(_enroll(hub))
    second[0].join(timeout=60)
    assert not second[0].is_alive()

    assert len(minted) == 2
    assert sum(not _revoked(hub, t) for t in minted) == 1
