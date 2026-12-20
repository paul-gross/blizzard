"""A real host over a seeded store, its file written by :func:`write_minimal_host`, and its hosted app — shared by
the host record tests."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from tests.support.composed_host import config_of, open_host
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.host_seed import seed_host, seed_runners
from tests.support.hub_tokens import seal_runner_token
from tests.support.runner_fakes import make_store
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.runner.app import HostedApp, build_hosted_app
from winter_fleet.runner.composition import HostProcess, RegistryOverrides
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore


@contextmanager
def seeded_host(
    tmp_path: Path,
    *,
    top: str = "",
    workspace: str = "",
    runner: str = "",
    projects: str = "[]",
    overrides: RegistryOverrides | None = None,
) -> Generator[tuple[HostProcess, HostedApp]]:
    """The host at ``tmp_path``, its runner registered and its file's records seeded, and its hosted app, its graph's
    registrations replaced by ``overrides``; the other keyword arguments are :func:`write_minimal_host`'s."""
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"\n{top}', workspace=workspace, runner=runner, projects=projects)
    store = make_store(url, TEST_RUNNER_ID)
    config = load_host_config(tmp_path)
    RunnerIdentityStore(store.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, config.runners[0].name, datetime.now(UTC))
    )
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    config = seed_host(config, {}, clock=SystemClock())
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    opened = open_host(config, ready, overrides=overrides)
    process = opened.host
    app = build_hosted_app(config_of(opened.runners[0]), opened)
    try:
        yield process, app
    finally:
        app.close()
        opened.close()
