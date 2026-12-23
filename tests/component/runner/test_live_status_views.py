"""After a live settings edit and a registering pass, the host's runner list, readiness and runner status report the
runner's current name, gates, projects and bindings (component tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import host_runners, open_host, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, TEST_WORKSPACE_ID, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.runner_fakes import FakeHub, make_store
from tests.support.runner_units import runner_settings_unit
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.settings_record.vocabulary import Change
from winter_fleet.foundation.sweep_passes import SweepPassOutcome
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.stores import RunnerStores

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")


def _binding(project: str) -> str:
    return f'[{{project = "{project}", workspace = "{TEST_WORKSPACE_ID}"}}]'


def test_a_live_rename_and_edit_show_in_the_host_list_readiness_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', projects=_binding("pr_a"), runner='gates = ["plan"]')
    config = load_host_config(tmp_path)
    store = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, config.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    opened = open_host(config, ready)
    hosted = build_hosted_app(config.host_view(), opened)
    runner = host_runners(opened.host)[0]
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None
    settings = runner_get(runner, RunnerStores).settings
    hub = FakeHub(default_runner_id=TEST_RUNNER_ID)

    def register(ctx: LoopContext) -> None:
        Registration(replace(ctx, hub=hub)).run()

    monkeypatch.setattr(loop_wiring, "tick", register)
    try:
        with TestClient(hosted.app) as client:

            def read() -> tuple[Any, Any, Any]:
                (listed,) = client.get("/api/host/runners").json()["items"]
                (ready_view,) = client.get("/api/ready").json()["runners"]
                return listed, ready_view, client.get(f"/runners/{TEST_RUNNER_ID}/api/runner").json()

            assert hosted.steppers[0].request().outcome is SweepPassOutcome.COMPLETED
            listed, ready_view, status = read()
            assert (listed["name"], ready_view["name"], status["runner_name"]) == ("runner-local",) * 3
            assert status["gates"] == ["plan"]

            with runner_settings_unit(settings) as tx:
                settings.write(
                    Change(
                        "edit",
                        sets={
                            "name": "renamed",
                            "gates": ["review"],
                            "projects": [{"project": "pr_b", "workspace": TEST_WORKSPACE_ID}],
                        },
                    ),
                    if_match=settings.snapshot().revision,
                    validate=reader.validate,
                    door="api",
                    actor="test",
                    transaction=tx,
                )
            assert hosted.steppers[0].request().outcome is SweepPassOutcome.COMPLETED
            listed, ready_view, status = read()

        assert (listed["name"], ready_view["name"], status["runner_name"]) == ("renamed",) * 3
        assert [binding["project"] for binding in listed["bindings"]] == ["pr_b"]
        assert [binding["project"] for binding in status["capacities"]["bindings"]] == ["pr_b"]
        assert status["gates"] == ["review"]
        assert [served["entry"] for served in status["served_projects"]] == ["pr_b"]
    finally:
        hosted.close()
        opened.close()
