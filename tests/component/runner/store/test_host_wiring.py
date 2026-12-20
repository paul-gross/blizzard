"""Host wiring preserves the connection binding on cross-kind writes."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

import pytest
from sqlalchemy import Engine, func, select

from tests.support.composed_host import host_get, open_host, runner_get
from tests.support.host_files import host_config_of
from tests.support.runner_fakes import make_store, migrated_store_at
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.unit_errors import TransactionMisuse
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.store import schema
from winter_fleet.runner.store.errors import RunnerStoreErrorFactory
from winter_fleet.runner.store.internal.transactions import RunnerBoundTransactions, RunnerTransactions
from winter_fleet.runner.store.scoped import RunnerStoreConnections, RunnerUnbound
from winter_fleet.runner.store.wiring import build_host_stores


class _Attempt(TypedDict):
    slug: str
    sampled_at: datetime
    payload: str
    report_kind: str
    report_payload: str


def test_cross_kind_report_is_bound_or_rolled_back(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'host.db'}")
    errors = RunnerStoreErrorFactory(get_logger("test"))
    attempt: _Attempt = {
        "slug": "sample",
        "sampled_at": datetime(2026, 1, 1, tzinfo=UTC),
        "payload": "{}",
        "report_kind": "sampled",
        "report_payload": "{}",
    }
    unbound = build_host_stores(store.engine, errors=errors, clock=SystemClock())
    with pytest.raises(RunnerUnbound):
        unbound.external_usage.record_external_usage_attempt(**attempt)
    with store.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(schema.external_usage_samples)).scalar_one() == 0
    bound = build_host_stores(store.engine, errors=errors, clock=SystemClock(), runner_id="rn_test")
    bound.external_usage.record_external_usage_attempt(**attempt)
    with store.engine.connect() as conn:
        assert (
            conn.execute(
                select(schema.outbound_buffer.c.runner_id).where(schema.outbound_buffer.c.runner_id == "rn_test")
            ).scalar_one()
            == "rn_test"
        )
        assert conn.execute(select(func.count()).select_from(schema.external_usage_samples)).scalar_one() == 1


def test_the_host_and_each_runner_hold_their_own_unit_opener(tmp_path: Path) -> None:
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    runners = [BuiltRunner(rid, dataclasses.replace(config, runner_id=rid)) for rid in ("rn_a", "rn_b")]
    opened = open_host(host_config_of(config), runners)
    try:
        engine = host_get(opened.host, Engine)
        errors = RunnerStoreErrorFactory(get_logger("test"))
        for runner_id in ("rn_a", "rn_b"):
            store = RunnerStoreConnections(engine, errors, runner_id)
            with store.begin() as conn:
                conn.execute(
                    store.insert(schema.leases).values(
                        lease_id=f"lease_{runner_id}",
                        chunk_id="ch",
                        epoch=1,
                        created_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
        host_units = host_get(opened.host, RunnerTransactions)
        with pytest.raises(TransactionMisuse), host_units.begin() as unit:
            unit.lock_set(leases=["lease_rn_a"])
        for runner in opened.runners:
            with runner_get(runner, RunnerBoundTransactions).begin() as unit:
                unit.lock_set(leases=[f"lease_{runner.runner_id}"])
    finally:
        opened.close()
