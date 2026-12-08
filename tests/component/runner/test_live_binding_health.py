"""A live binding edit reaches the harness health probes, not only the loop config."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import blizzard.runner.composition as composition
from blizzard.foundation.clock import SystemClock
from blizzard.foundation.settings_record.vocabulary import Change
from blizzard.runner.api.harness_health import harness_health_list
from blizzard.runner.harness.harness_set import HarnessSets
from blizzard.runner.harness.health_cache import IReadHarnessHealth
from blizzard.runner.harness.registry import ICurrentHarnessRegistry, IHarnessKnownRegistry
from blizzard.runner.hub.identity import RunnerIdentity
from blizzard.runner.settings_reader import RunnerSettingsReader
from blizzard.runner.store.internal.identity_store import RunnerIdentityStore
from blizzard.runner.stores import RunnerStores
from tests.support import composed_host
from tests.support.composed_host import host_runners, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import make_store


def test_binding_change_rebuilds_health_probes_at_new_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BZ_HUB_TOKEN_RUNNER_LOCAL", "test-token")
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    path = write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        workspace='provider = "winter"\nroot = "first"',
        projects='[{project = "pr_a", workspace = "workspace-local"}]',
    )
    path.write_text(path.read_text() + '\n[[workspace]]\nid = "second"\nprovider = "winter"\nroot = "second"\n')
    host_config = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host_config.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host_config, clock=SystemClock())
    assert not halted
    roots: list[tuple[str, ...]] = []
    build = composition.build_production_harnesses

    def capture(*args: Any, **kwargs: Any) -> Any:
        roots.append(tuple(kwargs["spawn_roots"]))
        return build(*args, **kwargs)

    monkeypatch.setattr(composition, "build_production_harnesses", capture)
    host = composed_host.build_host_process(host_config, ready)
    runner = host_runners(host)[0]
    stepper = stepper_of(runner)
    try:
        before = stepper._context()  # pyright: ignore[reportPrivateUsage]
        held = runner_get(runner, HarnessSets).retain("running")
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        settings = runner_get(runner, RunnerStores).settings
        settings.write(
            Change("edit", sets={"projects": [{"project": "pr_a", "workspace": "second"}]}),
            if_match=settings.snapshot().revision,
            validate=reader.validate,
            door="api",
            actor="test",
        )
        after = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert roots[-2:] == [("first",), ("second",)]
        assert after.harness_health is not before.harness_health
        assert runner_get(runner, HarnessSets).lookup("running") is held
    finally:
        stepper.close()
        host.close()


def test_health_listing_tracks_published_harnesses_after_settings_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BZ_HUB_TOKEN_RUNNER_LOCAL", "test-token")
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    config = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, config.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    host = composed_host.build_host_process(config, ready)
    runner = host_runners(host)[0]
    stepper = stepper_of(runner)
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    settings = runner_get(runner, RunnerStores).settings
    current = runner_get(runner, ICurrentHarnessRegistry)
    known = runner_get(runner, IHarnessKnownRegistry)
    health = runner_get(runner, IReadHarnessHealth)

    def ids() -> set[str]:
        return {item.harness_id for item in harness_health_list(current, health).items}

    try:
        assert "opencode" in ids()
        for enabled in (False, True):
            settings.write(
                Change("edit", sets={"opencode.enabled": enabled}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
            )
            stepper._context()  # pyright: ignore[reportPrivateUsage]
            assert ("opencode" in ids()) is enabled
            assert "opencode" in known.known_harnesses
    finally:
        stepper.close()
        host.close()
