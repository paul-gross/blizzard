"""``PUT /api/host/runners/{runner_id}/token`` over a real host: the replaced token is sealed in the host store and the
runner takes it up at its next identity check, whatever its verdict; an unknown runner, a retired one, a blank value
and a non-superuser session are refused; and the value appears in no response or log record."""

from __future__ import annotations

import dataclasses
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from blizzard.auth_core import Role
from blizzard.foundation.clock import SystemClock
from blizzard.foundation.runner_identity_state import IdentityState
from blizzard.foundation.runner_tokens import RunnerTokenRefusalReason
from blizzard.runner.app import build_hosted_app
from blizzard.runner.auth.session import CookieNames, RunnerSession, SessionCookie
from blizzard.runner.cli.runtime import seed_runners
from blizzard.runner.composition import RunnerProcess
from blizzard.runner.config import RunnerConfig
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_keys import ENV_HOST_SECRET_KEY
from blizzard.runner.host_layout import HostLayout
from blizzard.runner.hub.client import TokenIdentity, TokenRefusal
from blizzard.runner.hub.held_token import HubTokenHolder
from blizzard.runner.hub.sealed_tokens import HubTokens, StoredToken
from blizzard.runner.lifecycle.identity_check import IdentityCheck
from blizzard.runner.stores import HostStores
from tests.support.composed_host import build_host_process, host_get, host_runners, open_host, runner_get
from tests.support.config_inputs import create_runner_app, load_host_config
from tests.support.hub_tokens import host_hub_tokens
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import migrated_store_at

_RUNNER = "rn_one"
_HALTED = "rn_halted"
_OLD = "tok-old"
_NEW = "tok-new-value"


class _PresentedTokenHub:
    """A hub answering the identity read for the token the runner presents: a known one names its runner, any other
    is refused for ``refusal``."""

    def __init__(self, held: HubTokenHolder, known: dict[str, str], refusal: RunnerTokenRefusalReason) -> None:
        self._held = held
        self._known = known
        self._refusal = refusal

    def identity(self) -> TokenIdentity | TokenRefusal:
        presented = self._held.auth_headers().get("Authorization", "").removeprefix("Bearer ")
        runner_id = self._known.get(presented)
        if runner_id is None:
            return TokenRefusal(reason=self._refusal, runner_id=_RUNNER)
        return TokenIdentity(runner_id=runner_id, runner_name="r-one")


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HostConfig:
    """A host of one runner holding a token and one halted for holding none."""
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    monkeypatch.setenv("BZ_HUB_TOKEN_R_ONE", _OLD)
    db_url = f"sqlite:///{tmp_path / 'host.db'}"
    migrated_store_at(db_url)
    HostLayout(tmp_path).config_path.write_text(
        f'db_url = "{db_url}"\nhub_url = "http://127.0.0.1:9"\nhost_token = "tok-host"\n\n[[workspace]]\nid = "workspace-local"\n\n'
        f'[[runner]]\nid = "{_RUNNER}"\nname = "r-one"\nprojects = []\n\n'
        f'[[runner]]\nid = "{_HALTED}"\nname = "r-halted"\nprojects = []\n'
    )
    return load_host_config(tmp_path)


@contextmanager
def _served(config: HostConfig) -> Generator[tuple[TestClient, RunnerProcess]]:
    ready, halted = seed_runners(config, clock=SystemClock())
    assert [item.id for item in halted] == [_HALTED]
    opened = open_host(config, ready, halted=halted)
    graph = opened.host
    hosted = build_hosted_app(ready[0].config, host=opened)
    hosted.app.state.hub_auth_mode = SimpleNamespace(enabled=lambda: False)
    try:
        with TestClient(hosted.app) as client:
            yield client, host_runners(graph)[0]
    finally:
        hosted.close()
        opened.close()


def _check(runner: RunnerProcess, refusal: RunnerTokenRefusalReason = RunnerTokenRefusalReason.UNKNOWN) -> None:
    stepper = stepper_of(runner)
    try:
        ctx = stepper._context()  # pyright: ignore[reportPrivateUsage]
        hub = _PresentedTokenHub(
            runner_get(runner, HubTokenHolder), {_OLD: runner.runner_id, _NEW: runner.runner_id}, refusal
        )
        IdentityCheck(dataclasses.replace(ctx, token_identity=hub)).run()
    finally:
        stepper.close()


def _put(client: TestClient, runner_id: str, token: str) -> int:
    return client.put(f"/api/host/runners/{runner_id}/token", json={"token": token}).status_code


@pytest.mark.parametrize("before", [IdentityState.REFUSED, IdentityState.MATCHED])
def test_a_replaced_token_is_taken_up_at_the_next_identity_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: IdentityState
) -> None:
    config = _host(tmp_path, monkeypatch)
    if before is IdentityState.REFUSED:
        monkeypatch.setenv("BZ_HUB_TOKEN_R_ONE", "tok-refused")
    with _served(config) as (client, runner):
        _check(runner)
        assert runner.identity_verdict.verdict().state is before

        assert _put(client, _RUNNER, _NEW) == 204
        _check(runner)

        assert runner.identity_verdict.verdict().state is IdentityState.MATCHED
        assert runner_get(runner, HubTokenHolder).auth_headers() == {"Authorization": f"Bearer {_NEW}"}
    with host_hub_tokens(config.root, config.db_url) as tokens:
        assert tokens.stored(_RUNNER) == StoredToken.opened(_NEW, 2)


def test_a_lost_key_leaves_the_runner_refusing_until_its_token_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _host(tmp_path, monkeypatch)
    seed_runners(config, clock=SystemClock())
    shutil.rmtree(tmp_path / "data" / "secret-keys")
    with _served(load_host_config(tmp_path)) as (client, runner):
        _check(runner)
        assert runner.identity_verdict.verdict().state is IdentityState.REFUSED

        assert _put(client, _RUNNER, _NEW) == 204
        _check(runner)

        assert runner.identity_verdict.verdict().state is IdentityState.MATCHED


def test_the_route_refuses_unknown_retired_blank_and_never_echoes_or_logs_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _host(tmp_path, monkeypatch)
    monkeypatch.setenv("BZ_HUB_TOKEN_R_ONE", "tok-retired")
    with _served(config) as (client, runner), capture_logs() as logs:
        responses = [client.put("/api/host/runners/rn_nobody/token", json={"token": _NEW})]
        assert (responses[-1].status_code, responses[-1].json()["code"]) == (404, "runner_unknown")

        responses.append(client.put(f"/api/host/runners/{_RUNNER}/token", json={"token": "  "}))
        assert (responses[-1].status_code, responses[-1].json()["code"]) == (422, "token_blank")

        responses.append(client.put(f"/api/host/runners/{_HALTED}/token", json={"token": _NEW}))
        assert responses[-1].status_code == 204

        _check(runner, RunnerTokenRefusalReason.RETIRED)
        responses.append(client.put(f"/api/host/runners/{_RUNNER}/token", json={"token": _NEW}))
        assert (responses[-1].status_code, responses[-1].json()["code"]) == (409, "runner_retired")

        responses.append(
            client.put(
                f"/api/host/runners/{_HALTED}/token",
                json={"token": _NEW},
                headers={"X-Blizzard-Lease-Token": "worker-token"},
            )
        )
        assert responses[-1].status_code == 401

    assert all(_NEW not in response.text for response in responses)
    assert all(_NEW not in str(record) for record in logs)
    with host_hub_tokens(config.root, config.db_url) as tokens:
        assert tokens.stored(_HALTED) == StoredToken.opened(_NEW, 1)
        assert tokens.stored(_RUNNER) == StoredToken.opened("tok-retired", 1)


def test_a_non_superuser_session_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _host(tmp_path, monkeypatch)
    with _served(config) as (client, _):
        app = cast(FastAPI, client.app)
        app.state.hub_auth_mode = SimpleNamespace(enabled=lambda: True)
        names = CookieNames(_RUNNER)
        app.state.federation = SimpleNamespace(cookie_names=lambda: names)
        secret = b"test-hub-token-session-secret"
        app.state.session_secret = secret
        now = datetime.now(UTC)
        for role, expected in ((Role.CONTRIBUTOR, 403), (Role.SUPERUSER, 204)):
            client.cookies.set(
                names.session, SessionCookie(secret).mint(RunnerSession("alice", role, now, now + timedelta(hours=1)))
            )
            response = client.put(f"/api/host/runners/{_RUNNER}/token", json={"token": _NEW})
            assert response.status_code == expected, response.text
            if expected == 403:
                assert response.json()["code"] == "superuser_required"
                assert _NEW not in response.text


def test_one_resolved_instance_serves_the_host_the_route_and_every_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _host(tmp_path, monkeypatch)
    monkeypatch.setenv("BZ_HUB_TOKEN_R_HALTED", _OLD)
    ready, halted = seed_runners(config, clock=SystemClock())
    assert not halted
    opened = open_host(config, ready)
    graph = opened.host
    hosted = build_hosted_app(ready[0].config, host=opened)
    try:
        tokens = opened.root.owner.resolver.get(HubTokens)
        assert tokens is host_get(graph, HubTokens)
        assert opened.root.owner.resolver.get(cast("type[HubTokens | None]", HubTokens | None)) is tokens
        assert len(host_runners(graph)) == 2
        for runner in host_runners(graph):
            _check(runner)
            assert runner_get(runner, HubTokenHolder).auth_headers() == {"Authorization": f"Bearer {_OLD}"}

        for runner in host_runners(graph):
            tokens.replace(runner.runner_id, _NEW, verdict=None)
        for runner in host_runners(graph):
            _check(runner)
            assert runner_get(runner, HubTokenHolder).auth_headers() == {"Authorization": f"Bearer {_NEW}"}
    finally:
        hosted.close()
        opened.close()


def test_a_host_built_with_no_key_mints_only_on_its_first_seal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _host(tmp_path, monkeypatch)
    ready, _ = seed_runners(config, clock=SystemClock())
    # Back to a host that holds no key and no row: a graph built without seeding.
    keys_dir = HostLayout(tmp_path).secret_keys_dir
    seeded = build_host_process(config)
    host_get(seeded, HostStores).hub_tokens.drop(_RUNNER)
    seeded.close()
    shutil.rmtree(keys_dir)
    unseeded = [dataclasses.replace(built, token=StoredToken.absent()) for built in ready]

    opened = open_host(config, unseeded)
    hosted = build_hosted_app(unseeded[0].config, host=opened)
    hosted.app.state.hub_auth_mode = SimpleNamespace(enabled=lambda: False)
    try:
        with TestClient(hosted.app) as client:
            runner = host_runners(opened.host)[0]
            _check(runner)
            assert host_get(opened.host, HubTokens).stored(_RUNNER) == StoredToken.absent()
            assert not keys_dir.exists()

            assert _put(client, _RUNNER, _NEW) == 204
            assert keys_dir.exists()
            _check(runner)

            assert runner.identity_verdict.verdict().state is IdentityState.MATCHED
            assert runner_get(runner, HubTokenHolder).auth_headers() == {"Authorization": f"Bearer {_NEW}"}
    finally:
        hosted.close()
        opened.close()


def _host_free(tmp_path: Path, **handed: object) -> TestClient:
    """A client over an app built without a host root, serving ``_RUNNER`` and handed ``handed``, its human lane
    ungated."""
    db_url = f"sqlite:///{tmp_path / 'host.db'}"
    app = create_runner_app(RunnerConfig(root=tmp_path, db_url=db_url, runner_id=_RUNNER), **handed)
    app.state.hub_auth_mode = SimpleNamespace(enabled=lambda: False)
    return TestClient(app)


def test_an_app_handed_no_tokens_finds_an_unknown_runner_then_refuses_its_own(tmp_path: Path) -> None:
    client = _host_free(tmp_path)

    unknown = client.put("/api/host/runners/rn_nobody/token", json={"token": _NEW})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "runner_unknown")
    served = client.put(f"/api/host/runners/{_RUNNER}/token", json={"token": _NEW})
    assert (served.status_code, served.json()["detail"]) == (
        503,
        "sealed hub tokens not wired — start via `blizzard runner host`",
    )


def test_an_app_handed_tokens_seals_its_served_runners_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_HOST_SECRET_KEY, raising=False)
    db_url = f"sqlite:///{tmp_path / 'host.db'}"
    migrated_store_at(db_url)
    with host_hub_tokens(tmp_path, db_url) as tokens:
        assert _put(_host_free(tmp_path, hub_tokens=tokens), _RUNNER, _NEW) == 204
        assert tokens.stored(_RUNNER) == StoredToken.opened(_NEW, 1)
