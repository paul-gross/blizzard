"""A host start reads each runner's token from its sealed row in the host store, keyed by the runner's id so a rename
keeps it, and a row that does not open leaves its runner refusing on its own."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.support.composed_host import build_host_process, config_of, host_runners, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import migrated_store_at
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_keys import ENV_HOST_SECRET_KEY
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hub.held_token import HubTokenHolder
from winter_fleet.runner.hub.sealed_tokens import StoredTokenState
from winter_fleet.runner.lifecycle.identity_check import IdentityCheck, TickScope, tick_scope

_RUNNERS = {"rn_env": ("r-env", "tok-env"), "rn_dot": ("r-dot", "tok-dot"), "rn_file": ("r-file", "tok-file")}


def _host_text(db_url: str, *, dot_name: str = "r-dot") -> str:
    runners = "".join(
        f'\n[[runner]]\nid = "{runner_id}"\nname = "{dot_name if runner_id == "rn_dot" else name}"\nprojects = []\n'
        for runner_id, (name, _) in _RUNNERS.items()
    )
    return (
        f'db_url = "{db_url}"\nhub_url = "http://127.0.0.1:9"\nhost_token = "tok-host"\n\n'
        f'[[workspace]]\nid = "workspace-local"\n{runners}'
    )


def _sealed_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, key: str | None = None) -> HostConfig:
    """A host whose every runner's token is sealed in its store, under ``key`` when given, else its directory's."""
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    if key is not None:
        monkeypatch.setenv(ENV_HOST_SECRET_KEY, key)
    db_url = f"sqlite:///{tmp_path / 'host.db'}"
    migrated_store_at(db_url)
    HostLayout(tmp_path).config_path.write_text(_host_text(db_url))
    for runner_id, (_, token) in _RUNNERS.items():
        seal_runner_token(tmp_path, db_url, runner_id, token)
    return load_host_config(tmp_path)


def _seeded(config: HostConfig) -> dict[str, BuiltRunner]:
    ready, halted = seed_runners(config, clock=SystemClock())
    assert halted == []
    return {built.id: built for built in ready}


def test_a_renamed_runner_keeps_presenting_its_sealed_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _sealed_host(tmp_path, monkeypatch)
    _seeded(config)
    HostLayout(tmp_path).config_path.write_text(_host_text(config.db_url, dot_name="r-renamed"))

    renamed = load_host_config(tmp_path)
    built = _seeded(renamed)

    assert built["rn_dot"].config.name == "r-renamed"
    graph = build_host_process(renamed, list(built.values()))
    try:
        runner = next(runner for runner in host_runners(graph) if config_of(runner).runner_id == "rn_dot")
        assert runner_get(runner, HubTokenHolder).auth_headers() == {"Authorization": "Bearer tok-dot"}
    finally:
        graph.close()


@pytest.mark.parametrize("lost", ["directory-deleted", "variable-swapped"])
def test_a_lost_key_leaves_each_runner_built_and_refusing_with_the_token_set_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lost: str
) -> None:
    config = _sealed_host(tmp_path, monkeypatch, key="A" * 43 + "=" if lost == "variable-swapped" else None)
    _seeded(config)
    if lost == "directory-deleted":
        shutil.rmtree(tmp_path / "data" / "secret-keys")
    else:
        monkeypatch.setenv(ENV_HOST_SECRET_KEY, "B" * 43 + "=")
    capsys.readouterr()

    built = _seeded(load_host_config(tmp_path))

    assert {runner.token.state for runner in built.values()} == {StoredTokenState.UNREADABLE}
    assert {runner.config.hub_token for runner in built.values()} == {""}
    out = capsys.readouterr().out
    for name, _ in _RUNNERS.values():
        assert f"`winter-fleet runner token set --runner {name}`" in out
    graph = build_host_process(config, list(built.values()))
    try:
        runner = host_runners(graph)[0]
        assert runner_get(runner, HubTokenHolder).auth_headers() == {}
        stepper = stepper_of(runner)
        try:
            ctx = stepper._context()  # pyright: ignore[reportPrivateUsage]
            # The hub URL answers nothing: had the check asked it, the verdict would still be unchecked.
            IdentityCheck(ctx).run()
        finally:
            stepper.close()
        verdict = runner.identity_verdict.verdict()
        assert verdict.state is IdentityState.REFUSED
        assert verdict.reset_command is not None
        assert f"winter-fleet runner token set --runner {config_of(runner).runner_id}`" in verdict.reset_command
        assert tick_scope(verdict, registration_checks=False) is TickScope.SKIP
    finally:
        graph.close()
