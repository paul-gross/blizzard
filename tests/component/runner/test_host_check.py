"""``winter-fleet runner host --check`` (component tier): every check a start would make, each error named, and nothing
started — no socket, no lock, no store write."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.config_inputs import host_runtime_of, load_host_config, selector_over
from tests.support.host_files import load_runner_config
from tests.support.host_seed import seed_runners
from tests.support.runner_fakes import make_store
from tests.support.runner_init_fakes import FakeInitHub, FakeTokenIdentityReader, InitRunner, init_runner
from tests.support.runner_units import host_settings_unit, runner_settings_unit
from winter_fleet.cli.main import services
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.runner.host_layout import HostLayout, migrate_remedy
from winter_fleet.runner.hub.client import HubClientError, TokenIdentity, TokenRefusal
from winter_fleet.runner.runtime import migration_runner, sqlite_store_file
from winter_fleet.runner.store.internal.host_settings_store import HostSettingsStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore

_HUB = "http://hub.test:8421"


def _joined(tmp_path: Path, hub: FakeInitHub) -> Path:
    root = tmp_path / "host"
    result = init_runner(hub).invoke(services, ["runner", "init", str(root), "--hub", _HUB])
    assert result.exit_code == 0, result.output
    return root


def _check(hub: FakeInitHub, root: Path, *args: str) -> Result:
    cli: InitRunner = init_runner(hub)
    return cli.invoke(services, ["runner", "host", "--dir", str(root), "--check", *args])


def _nothing_started(root: Path) -> None:
    layout = HostLayout(root)
    assert not layout.socket_path.exists()


def test_a_valid_host_checks_clean_resolving_each_token_to_its_id(tmp_path: Path, fake_init_hub: FakeInitHub) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    lock_before = layout.lock_path.stat().st_mtime_ns if layout.lock_path.exists() else None

    result = _check(fake_init_hub, root)

    assert result.exit_code == 0, result.output
    assert "runner runner-local (rn_init1): its token (sealed in the host store) resolves to its id" in result.output
    assert "host ok" in result.output
    _nothing_started(root)
    assert (layout.lock_path.stat().st_mtime_ns if layout.lock_path.exists() else None) == lock_before


def test_check_previews_seed_and_honors_stored_values_without_writing(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    original = layout.config_path.read_text()
    layout.config_path.write_text(original.replace("agents = 1", 'agents = "invalid"'))
    host = load_host_config(root)
    settings = RunnerSettingsStore(make_store(host.db_url, "rn_init1").connections, SystemClock())
    before = settings.snapshot()
    refused = _check(fake_init_hub, root)
    assert refused.exit_code != 0 and "agents" in refused.output
    assert settings.snapshot() == before
    assert not settings.changes(limit=100)

    layout.config_path.write_text(original.replace("agents = 1", "agents = 3"))
    host = load_host_config(root)
    ready, halted = seed_runners(host, clock=SystemClock())
    assert ready and not halted
    snapshot = settings.snapshot()
    layout.config_path.write_text(original.replace("agents = 1", 'agents = "invalid"'))
    checked = _check(fake_init_hub, root)
    assert checked.exit_code == 0, checked.output
    assert settings.snapshot() == snapshot
    with runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", unsets=frozenset({"agents"})),
            if_match=snapshot.revision,
            validate=lambda _: {},
            door="cli",
            actor="test",
            transaction=tx,
        )
    snapshot = settings.snapshot()
    history = settings.changes(limit=100)
    checked = _check(fake_init_hub, root)
    assert checked.exit_code != 0 and "has no agents" in checked.output
    assert settings.snapshot() == snapshot and settings.changes(limit=100) == history


def test_a_token_that_resolves_to_another_runner_is_named_with_both_ids(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    fake_init_hub.identity = FakeTokenIdentityReader(TokenIdentity(runner_id="rn_other", runner_name="other"))

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    assert "runner runner-local (rn_init1)" in result.output
    assert "resolves to runner rn_other, not the configured rn_init1" in result.output
    _nothing_started(root)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (HubClientError("GET /api/fleet/identity failed: refused"), "cannot resolve its token at the hub"),
        (TokenRefusal(reason=RunnerTokenRefusalReason.REVOKED, runner_id="rn_init1"), "refuses its token"),
        (TokenRefusal(reason=RunnerTokenRefusalReason.UNKNOWN), "refuses its token"),
    ],
)
def test_an_unreachable_hub_and_a_refused_token_are_errors_of_the_token_check(
    tmp_path: Path, fake_init_hub: FakeInitHub, answer: HubClientError | TokenRefusal, said: str
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    fake_init_hub.identity = FakeTokenIdentityReader(answer)

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    assert said in result.output and _HUB in result.output
    _nothing_started(root)


def test_a_store_not_at_the_expected_revision_is_an_error_naming_the_migrate_command(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    migration_runner(host_runtime_of(root).init(selector_over())).downgrade("20261111_1000_binding_targets")

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    assert "store:" in result.output and migrate_remedy(root) in " ".join(result.output.split())
    _nothing_started(root)


def test_every_runner_error_and_the_store_revision_are_reported_together(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    layout.config_path.write_text(
        layout.config_path.read_text().replace(
            'subscription = "anthropic"', 'subscription = "anthropic"\nmax_agents = 3'
        )
    )
    migration_runner(host_runtime_of(root).init(selector_over())).downgrade("20261111_1000_binding_targets")

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    assert "store:" in result.output
    assert "runner runner-local" in result.output and "'max_agents' has no home" in result.output


def test_every_host_error_is_named_and_a_file_that_is_refused_goes_no_further(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    layout.config_path.write_text('max_agents = 3\ntoken_env = "T"\n' + layout.config_path.read_text())

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    lines = [line for line in result.output.splitlines() if "host: " in line]
    assert len(lines) >= 2, result.output
    assert any("max_agents" in line for line in lines) and any("token_env" in line for line in lines)
    assert "host ok" not in result.output


def test_a_host_that_is_held_checks_clean_because_checking_takes_nothing(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    from winter_fleet.runner.host_layout import HostLock

    root = _joined(tmp_path, fake_init_hub)

    with HostLock.acquire(HostLayout(root)):
        result = _check(fake_init_hub, root)

    assert result.exit_code == 0, result.output


def test_host_check_is_the_one_cli_runner_probe_free_of_a_real_hub(tmp_path: Path) -> None:
    """With the refused local address the suite pins, a check that reached a real hub would fail on connection."""
    root = tmp_path / "host"
    assert init_runner().invoke(services, ["runner", "init", str(root)]).exit_code == 0

    result = CliRunner().invoke(services, ["runner", "host", "--dir", str(root), "--check"])

    assert result.exit_code != 0
    assert "cannot resolve its token" in result.output


def _reconfigure(root: Path, runner_id: str) -> None:
    layout = HostLayout(root)
    layout.config_path.write_text(layout.config_path.read_text().replace('id = "rn_init1"', f'id = "{runner_id}"'))


def test_a_store_that_names_another_runner_is_reported_with_both_ids_and_the_remedy(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    _reconfigure(root, "rn_other")
    fake_init_hub.identity = FakeTokenIdentityReader(TokenIdentity(runner_id="rn_other", runner_name="other"))

    result = _check(fake_init_hub, root)

    assert result.exit_code != 0
    assert "the store belongs to runner rn_init1, not the configured rn_other" in result.output
    assert "correct the `id` in the host file to rn_init1" in result.output
    assert f"winter-fleet runner store reset {root}" in result.output
    assert "high-water mark" in result.output
    _nothing_started(root)


def test_a_tick_over_a_store_that_names_another_runner_refuses_before_any_work(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    _reconfigure(root, "rn_other")

    result = init_runner(fake_init_hub).invoke(services, ["runner", "tick", "--dir", str(root)])

    assert result.exit_code != 0
    assert "the store belongs to runner rn_init1, not the configured rn_other" in result.output
    assert "correct the `id` in the host file to rn_init1" in result.output


def test_a_graduated_store_whose_identity_row_is_the_configured_id_checks_clean(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)

    assert "the store belongs" not in _check(fake_init_hub, root).output


def test_a_store_naming_the_configured_runner_and_another_is_refused_by_check_and_tick(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    with closing(sqlite3.connect(sqlite_store_file(load_runner_config(root).db_url))) as conn, conn:
        conn.execute(
            "INSERT INTO runner_identity (runner_id, runner_name, registered_at) "
            "SELECT 'rn_other', runner_name, registered_at FROM runner_identity"
        )

    checked = _check(fake_init_hub, root)
    ticked = init_runner(fake_init_hub).invoke(services, ["runner", "tick", "--dir", str(root)])

    for result in (checked, ticked):
        assert result.exit_code != 0
        assert "rn_init1" in result.output and "rn_other" in result.output
        assert "stop and restore the right store" in result.output
        assert "store reset" not in result.output
    _nothing_started(root)


def test_a_loop_the_file_names_wrongly_fails_the_check_naming_the_key_and_the_flag_overrides_it(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    layout.config_path.write_text('loop = "invalid"\n' + layout.config_path.read_text())

    refused = _check(fake_init_hub, root)
    overridden = _check(fake_init_hub, root, "--loop", "stepped")

    assert refused.exit_code != 0 and "host: loop: loop must be one of" in refused.output
    assert overridden.exit_code == 0, overridden.output
    _nothing_started(root)


def test_a_host_start_refuses_a_missing_worker_shell_naming_the_runner(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    import click

    from winter_fleet.runner.cli.runtime import serve_seeded

    built = SimpleNamespace(
        id="rn_1", config=SimpleNamespace(name="alpha", worker_shell=str(tmp_path / "no-such-shell"))
    )
    with pytest.raises(click.ClickException) as refused:
        serve_seeded(cast(Any, None), cast(Any, None), cast(Any, [built]), [], listening_file=None)
    assert "runner alpha" in refused.value.message
    assert "no-such-shell" in refused.value.message
    assert "does not exist" in refused.value.message


def test_disagreeing_runner_tool_profiles_are_refused_only_while_the_store_holds_no_host_profile(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _joined(tmp_path, fake_init_hub)
    layout = HostLayout(root)
    elsewhere = tmp_path / "tools"
    elsewhere.mkdir()
    layout.config_path.write_text(
        layout.config_path.read_text()
        + f'\n[[runner]]\nname = "second"\nprojects = []\n[runner.worker]\npath_prepend = ["{elsewhere}"]\n'
    )
    disagreement = "disagree on [runner.worker] path_prepend"

    refused = _check(fake_init_hub, root)
    assert refused.exit_code != 0 and disagreement in " ".join(refused.output.split()), refused.output

    store = HostSettingsStore(make_store(layout.default_db_url).connections, SystemClock())
    with host_settings_unit(store) as tx:
        store.write(
            Change("edit", sets={"tools.path_prepend": [str(elsewhere)]}),
            if_match=store.revision(),
            validate=lambda _: {},
            door="cli",
            actor="test",
            transaction=tx,
        )
    checked = _check(fake_init_hub, root)
    assert disagreement not in " ".join(checked.output.split()), checked.output
