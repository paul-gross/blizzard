"""The hub half of ``dev check-invariants`` over a stopped store (component tier, real sqlite): its verdicts, the
external-database confirmation, and the engine disposed — never the borrowed clock — however the check ends."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.config_inputs import hub_local_inputs, init_hub
from tests.support.invariant_engines import land_twice, watch_engines
from winter_fleet.cli.main import services
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.store.internal.invariants import HubInvariants


class _ClosableClock(FixedClock):
    closed = False

    def close(self) -> None:
        self.closed = True


def _check(root: Path, *extra: str, clock: FixedClock | None = None) -> Result:
    inputs = hub_local_inputs(clock=clock)
    return CliRunner().invoke(services, ["dev", "check-invariants", "--hub-dir", str(root), *extra], obj=inputs)


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("planted")


def test_a_healthy_store_holds_and_leaves_the_borrowed_clock_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path / "hub")
    engines = watch_engines(monkeypatch)
    clock = _ClosableClock(datetime(2026, 7, 14, tzinfo=UTC))

    result = _check(config.root, clock=clock)

    assert result.exit_code == 0, result.output
    assert "invariants hold" in result.output
    assert engines.events == ["open hub", "dispose hub"]
    assert not clock.closed


def test_a_violation_is_reported_and_the_engine_disposed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = init_hub(tmp_path / "hub")
    land_twice(config)
    engines = watch_engines(monkeypatch)

    result = _check(config.root)

    assert result.exit_code == 1, result.output
    assert "[hub:per-repo-land-idempotent] chunk ch_1 repo toy-api landed 2 times" in result.output
    assert engines.events == ["open hub", "dispose hub"]


@pytest.mark.parametrize("breaks", ["__init__", "run"])
def test_a_failure_after_the_engine_opened_still_disposes_it(
    breaks: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = init_hub(tmp_path / "hub")
    engines = watch_engines(monkeypatch)
    monkeypatch.setattr(HubInvariants, breaks, _fail)

    result = _check(config.root)

    assert result.exit_code != 0
    assert "planted" in str(result.exception)
    assert engines.events == ["open hub", "dispose hub"]


def test_a_database_outside_the_directory_is_refused_until_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = init_hub(tmp_path / "live")
    copy = tmp_path / "copy"
    shutil.copytree(live.root, copy)
    config_path = copy / live.config_path.name
    config_path.write_text(f'db_url = "{live.db_url}"\n' + config_path.read_text())
    engines = watch_engines(monkeypatch)

    refused = _check(copy)

    assert refused.exit_code == 1, refused.output
    assert str(copy) in refused.output
    assert engines.events == []

    allowed = _check(copy, "--allow-external-db")

    assert allowed.exit_code == 0, allowed.output
    assert engines.events == ["open hub", "dispose hub"]
