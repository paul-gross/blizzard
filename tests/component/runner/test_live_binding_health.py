"""A live binding edit reaches the harness health probes, not only the loop config."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import winter_fleet.runner.composition as composition
from tests.support import composed_host
from tests.support.composed_host import host_runners, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import make_store
from tests.support.runner_units import runner_settings_unit
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.harness.registry import IHarnessKnownRegistry
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.stores import RunnerStores

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")


def test_binding_change_rebuilds_health_probes_at_new_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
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
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"projects": [{"project": "pr_a", "workspace": "second"}]}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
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
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    config = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, config.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    opened = composed_host.open_host(config, ready)
    hosted = build_hosted_app(config.host_view(), opened)
    runner = host_runners(opened.host)[0]
    stepper = stepper_of(runner)
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    settings = runner_get(runner, RunnerStores).settings
    known = runner_get(runner, IHarnessKnownRegistry)

    try:
        with TestClient(hosted.app) as client:

            def check(enabled: bool) -> None:
                prefix = f"/runners/{TEST_RUNNER_ID}/api"
                health = client.get(f"{prefix}/harness-health")
                dashboard = client.get(f"{prefix}/dashboard")
                assert health.status_code == dashboard.status_code == 200
                for items in (health.json()["items"], dashboard.json()["harness_health"]["items"]):
                    assert ("opencode" in {item["harness_id"] for item in items}) is enabled

            check(True)
            for enabled in (False, True):
                with runner_settings_unit(settings) as tx:
                    settings.write(
                        Change("edit", sets={"opencode.enabled": enabled}),
                        if_match=settings.snapshot().revision,
                        validate=reader.validate,
                        door="api",
                        actor="test",
                        transaction=tx,
                    )
                stepper._context()  # pyright: ignore[reportPrivateUsage]
                check(enabled)
                assert "opencode" in known.known_harnesses
    finally:
        stepper.close()
        hosted.close()
