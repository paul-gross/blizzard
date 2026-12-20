"""The runner half of ``dev check-invariants`` and the runner's local root over a stopped store (component tier, real
sqlite): verdicts, the after-recovery checks, and the engine disposed however the check ends."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.config_inputs import load_host_config_for_store
from tests.support.invariant_engines import watch_engines
from tests.support.migrations.invariant_checker import insert
from tests.support.runner_invariant_specimens import corrupt, healthy
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.cli import invariants as runner_half
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.local_root import local_root
from winter_fleet.runner.status.invariants import IRunnerInvariantChecker
from winter_fleet.runner.store import schema
from winter_fleet.runner.store.internal.invariants import RunnerInvariants


def _check(root: Path) -> Result:
    return CliRunner().invoke(blizzard, ["dev", "check-invariants", "--runner-dir", str(root)])


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("planted")


def _leak_a_generation(root: Path) -> None:
    """A provisional generation naming no live process, which only the after-recovery check reports."""
    engine = create_engine_from_url(load_host_config_for_store(root).db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(schema.leases).values(
                    lease_id="lease_a",
                    chunk_id="ch_1",
                    epoch=1,
                    created_at=datetime(2026, 7, 14, tzinfo=UTC),
                    pid=999999,
                    process_start_time="start-999999",
                )
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(("broken", "exit_code"), [(False, 0), (True, 1)])
def test_a_verdict_disposes_the_engine(
    broken: bool, exit_code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy(tmp_path / "host")
    if broken:
        corrupt(tmp_path / "host")
    engines = watch_engines(monkeypatch)

    result = _check(tmp_path / "host")

    assert result.exit_code == exit_code, result.output
    assert ("runner:unique-env-binding" in result.output) is broken
    assert engines.events == ["open runner", "dispose runner"]


@pytest.mark.parametrize("breaks", ["__init__", "run"])
def test_a_failure_after_the_engine_opened_still_disposes_it(
    breaks: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy(tmp_path / "host")
    engines = watch_engines(monkeypatch)
    monkeypatch.setattr(RunnerInvariants, breaks, _fail)

    result = _check(tmp_path / "host")

    assert result.exit_code != 0
    assert "planted" in str(result.exception)
    assert engines.events == ["open runner", "dispose runner"]


def test_only_an_after_recovery_check_asks_whether_each_lease_process_is_live(tmp_path: Path) -> None:
    healthy(tmp_path / "host")
    _leak_a_generation(tmp_path / "host")
    config = load_host(str(tmp_path / "host")).host_view()

    with runner_half.open_check(config, after_recovery=True) as after:
        assert "runner:active-lease-process-is-live" in {v.invariant for v in after()}
    with runner_half.open_check(config, after_recovery=False) as before:
        assert "runner:active-lease-process-is-live" not in {v.invariant for v in before()}


def test_an_uninitialised_directory_is_refused_before_any_engine_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engines = watch_engines(monkeypatch)

    result = _check(tmp_path)

    assert result.exit_code == 1, result.output
    assert "not an initialized host" in result.output
    assert engines.events == []


def test_the_local_root_closes_itself_when_a_collaborator_fails_to_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy(tmp_path / "host")
    engines = watch_engines(monkeypatch)
    config = load_host(str(tmp_path / "host")).host_view()

    class _Unregistered:
        pass

    with (
        pytest.raises(Exception, match="_Unregistered"),
        local_root(
            config,
            owner="test",
            collaborators={"checker": IRunnerInvariantChecker, "missing": _Unregistered},
        ),
    ):
        raise AssertionError("the root opened")

    assert engines.events == ["open runner", "dispose runner"]
