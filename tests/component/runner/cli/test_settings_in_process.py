"""The operator CLI and settings API share their real wire contract."""

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from tests.support.composed_host import build_host_process, config_of, host_runners, open_host
from tests.support.config_inputs import create_runner_app, load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_host, seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.marks import mark_images
from tests.support.runner_fakes import make_store
from tests.support.runner_units import bound_runner_id, runner_settings_unit, transactions_over
from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.loop_wiring import RunnerStepper
from winter_fleet.runner.settings.authoring import RunnerSettingsAuthoring
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")


def test_cli_and_real_settings_routes_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    store = RunnerSettingsStore(base.connections, SystemClock())
    reader = RunnerSettingsReader(host, host.runners[0], store)
    assert host.runners[0].authored is not None
    assert host.runners[0].own is not None
    with runner_settings_unit(store) as tx:
        store.seed(host.runners[0].authored, (*reader.keys, *reader.aliases), validate=reader.validate, transaction=tx)
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    stepper = stepper_of(host_runners(graph)[0])
    app = create_runner_app(
        host.config_for_runner(host.runners[0], host.runners[0].own, ""),
        services={
            RunnerSettingsReader | None: reader,
            RunnerSettingsAuthoring | None: RunnerSettingsAuthoring(
                reader, store, HOST_REGISTRY, transactions_over(store), bound_runner_id(store), mark_images()
            ),
            RunnerStepper | None: stepper,
        },
    )

    race = False

    class RacingClient(TestClient):
        # The CLI enters and exits its client per command; the app's lifespan, whose end closes the graph its routes
        # resolve from, is not that client's to run.
        def __enter__(self) -> "RacingClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def patch(self, url: Any, **kwargs: Any) -> Any:
            if race:
                response = TestClient(app).patch(url, headers=kwargs["headers"], json={"set": {"agents": 3}})
                assert response.status_code == 200, response.text
            return super().patch(url, **kwargs)

    def factory(
        *,
        base_url: str = "",
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        uds: str | None = None,
    ) -> TestClient:
        return RacingClient(app, base_url=base_url, headers=dict(headers) if headers else None)

    collaborators = replace(CliCollaborators.production(), client_factory=factory)
    cli = CliRunner()

    def invoke(*args: str):
        return cli.invoke(runner_group, ["settings", *args, "--runner-url", "http://testserver"], obj=collaborators)

    try:
        before = invoke("get")
        assert before.exit_code == 0, before.output
        revision = json.loads(before.output)["revision"]
        changed = invoke("set", "models.aliases", '{ quick = "opus", deep = "sonnet" }')
        assert changed.exit_code == 0, changed.output
        assert json.loads(changed.output)["revision"] == revision + 1
        for alias in ("get", "show", "read"):
            result = invoke(alias, "models.aliases")
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)["value"] == {"quick": "opus", "deep": "sonnet"}
        invalid = invoke("set", "agents", '"bad"')
        assert invalid.exit_code != 0
        assert "agents" in invalid.output
        changes = invoke("changes")
        assert changes.exit_code == 0, changes.output
        assert json.loads(changes.output)["changes"][0]["revision"] == revision + 1
        unset = invoke("unset", "models.aliases")
        assert unset.exit_code == 0, unset.output
        assert json.loads(unset.output)["revision"] == revision + 2
        assert json.loads(invoke("get", "models.aliases").output)["value"] == {}
        race = True
        conflict = invoke("set", "agents", "4")
        race = False
        assert conflict.exit_code != 0
        assert "revision" in conflict.output.lower()
        assert json.loads(invoke("get", "agents").output)["value"] == 3
        assert json.loads(invoke("changes").output)["changes"][0]["revision"] == revision + 3
    finally:
        stepper.close()
        graph.close()


def test_cli_host_settings_round_trip_through_the_real_host_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\ntick_seconds = 5')
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    host = load_host_config(tmp_path)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    host = seed_host(host, {}, clock=SystemClock())
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    opened = open_host(host, ready)
    graph = opened.host
    hosted = build_hosted_app(config_of(host_runners(graph)[0]), opened)
    paths: list[str] = []

    class RecordingClient(TestClient):
        def request(self, method: str, url: Any, **kwargs: Any) -> Any:
            paths.append(str(url))
            return super().request(method, url, **kwargs)

    def factory(
        *,
        base_url: str = "",
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        uds: str | None = None,
    ) -> TestClient:
        return RecordingClient(hosted.app, base_url=base_url, headers=dict(headers) if headers else None)

    collaborators = replace(CliCollaborators.production(), client_factory=factory)
    cli = CliRunner()

    def invoke(*args: str):
        return cli.invoke(
            runner_group, ["settings", *args, "--host", "--runner-url", "http://testserver"], obj=collaborators
        )

    try:
        row = invoke("get", "tick_seconds")
        assert row.exit_code == 0, row.output
        assert json.loads(row.stdout)["value"] == 5
        assert json.loads(row.stdout)["source"] == "entry"
        revision = json.loads(invoke("get").stdout)["revision"]
        changed = invoke("set", "tracing.worker_program_services", '{ winter_cli = "winter-blizzard" }')
        assert changed.exit_code == 0, changed.output
        assert json.loads(changed.stdout)["revision"] == revision + 1
        assert json.loads(invoke("get", "tracing.worker_program_services").stdout)["value"] == {
            "winter_cli": "winter-blizzard"
        }
        refused = invoke("set", "port", "9")
        assert refused.exit_code != 0
        assert "winter-host.toml" in refused.output
        invalid = invoke("set", "tick_seconds", "0")
        assert invalid.exit_code != 0
        assert "tick_seconds" in invalid.output
        unset = invoke("unset", "tick_seconds")
        assert unset.exit_code == 0, unset.output
        assert json.loads(invoke("get", "tick_seconds").stdout)["source"] == "default"
        changes = json.loads(invoke("changes").stdout)["changes"]
        assert [c["revision"] for c in changes[:2]] == [revision + 2, revision + 1]
        assert {c["record_kind"] for c in changes[:2]} == {"host"}
        # The host's record is reached at the host root, never under a runner's prefix, and names no runner.
        assert paths and all(path.startswith("/api/host/settings") for path in paths)
        both = cli.invoke(
            runner_group,
            ["settings", "get", "--host", "--runner", "runner-local", "--runner-url", "http://testserver"],
            obj=collaborators,
        )
        assert both.exit_code == 2
        assert "mutually exclusive" in both.output
    finally:
        hosted.close()
        opened.close()
