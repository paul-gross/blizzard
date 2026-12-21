"""Offline invariant command over disposable stopped hosts and hubs."""

from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.config_inputs import hub_local_inputs, init_hub
from tests.support.invariant_engines import land_twice, watch_engines
from tests.support.runner_invariant_specimens import corrupt, healthy
from winter_fleet.cli.main import services
from winter_fleet.hub.store.internal.invariants import HubInvariants


def test_offline_runner_verdicts(tmp_path: Path) -> None:
    root = tmp_path / "host"
    healthy(root)
    runner = CliRunner()
    args = ["dev", "check-invariants", "--runner-dir", str(root)]
    clean = runner.invoke(services, args)
    assert clean.exit_code == 0, clean.output
    assert "invariants hold" in clean.output

    corrupt(root)
    broken = runner.invoke(services, args)
    assert broken.exit_code == 1, broken.output
    assert "runner:unique-env-binding" in broken.output

    restored = tmp_path / "restored"
    healthy(restored)
    clean_again = runner.invoke(services, ["dev", "check-invariants", "--runner-dir", str(restored)])
    assert clean_again.exit_code == 0, clean_again.output
    assert "invariants hold" in clean_again.output


def _both(host: Path, hub: Path) -> Result:
    args = ["dev", "check-invariants", "--runner-dir", str(host), "--hub-dir", str(hub)]
    return CliRunner().invoke(services, args, obj=hub_local_inputs())


def test_both_stores_report_the_runner_first_and_dispose_in_reverse_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy(tmp_path / "host")
    corrupt(tmp_path / "host")
    hub = init_hub(tmp_path / "hub")
    land_twice(hub)
    engines = watch_engines(monkeypatch)

    result = _both(tmp_path / "host", hub.root)

    assert result.exit_code == 1, result.output
    assert result.output.index("[runner:unique-env-binding]") < result.output.index("[hub:per-repo-land-idempotent]")
    assert engines.events == ["open runner", "open hub", "dispose hub", "dispose runner"]


def test_both_healthy_stores_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    healthy(tmp_path / "host")
    hub = init_hub(tmp_path / "hub")
    engines = watch_engines(monkeypatch)

    result = _both(tmp_path / "host", hub.root)

    assert result.exit_code == 0, result.output
    assert "invariants hold" in result.output
    assert engines.events == ["open runner", "open hub", "dispose hub", "dispose runner"]


def test_a_second_root_that_fails_to_open_closes_the_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    healthy(tmp_path / "host")
    hub = init_hub(tmp_path / "hub")
    engines = watch_engines(monkeypatch)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("planted")

    monkeypatch.setattr(HubInvariants, "__init__", fail)

    result = _both(tmp_path / "host", hub.root)

    assert "planted" in str(result.exception)
    assert engines.events == ["open runner", "open hub", "dispose hub", "dispose runner"]


def test_a_refused_config_opens_no_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    healthy(tmp_path / "host")
    engines = watch_engines(monkeypatch)

    result = _both(tmp_path / "host", tmp_path / "no-hub")

    assert result.exit_code == 1, result.output
    assert engines.events == []


def test_allow_external_db_alone_checks_nothing_and_is_refused() -> None:
    result = CliRunner().invoke(services, ["dev", "check-invariants", "--allow-external-db"])

    assert result.exit_code == 2, result.output
    assert "--runner-dir" in result.output
    assert "invariants hold" not in result.output


def test_a_stopped_store_and_a_live_endpoint_together_are_refused_before_any_store_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy(tmp_path / "host")
    engines = watch_engines(monkeypatch)
    args = ["dev", "check-invariants", "--runner-dir", str(tmp_path / "host"), "--hub-url", "http://127.0.0.1:1"]

    result = CliRunner().invoke(services, args)

    assert result.exit_code == 2, result.output
    assert "--hub-url ask running daemons and cannot be mixed" in result.output
    assert engines.events == []
