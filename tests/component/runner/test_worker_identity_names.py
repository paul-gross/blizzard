"""A worker's identity under both spellings: injection, the three enumerated filters, and runner secrets."""

from __future__ import annotations

import pytest

from winter_fleet.foundation.worker_identity import IDENTITY_NAMES, IDENTITY_VARIABLES
from winter_fleet.runner.harness.adapter import AcquiredEnvironment, WorkerPreamble
from winter_fleet.runner.harness.harness_shared import build_identity_env
from winter_fleet.runner.harness.wiring import worker_env_refusal
from winter_fleet.runner.lifecycle.takeover import bounded_takeover_env
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv

_TRACEPARENT = "00-0d338bce0f63eb7ab7992a965d508c04-74b20379223e78cb-01"
#: Runner settings that share the `WR_` prefix with the identity names, but are not identity.
_RUNNER_SETTINGS = ("WR_URL", "WR_DIR", "WR_LEASE", "WR_WORKER", "WR_TRACE_DEBUG")
_RUNNER_SECRETS = {
    "WR_HOST_TOKEN": "host-secret",
    "WR_HUB_TOKEN_R_CLAUDE": "hub-secret",
    "WR_SESSION_SECRET": "session-secret",
    "BZ_HOST_TOKEN": "old-host-secret",
    "BZ_HUB_TOKEN_R_CLAUDE": "old-hub-secret",
    "BZ_SESSION_SECRET": "old-session-secret",
}


def _preamble() -> WorkerPreamble:
    return WorkerPreamble(
        environments=[
            AcquiredEnvironment(environment_id="e1", workdir="/ws/e1"),
            AcquiredEnvironment(environment_id="e2", workdir="/ws/e2"),
        ],
        lease_id="lease_1",
        local_api_url="http://127.0.0.1:8431/runners/rn_1",
        lease_token="tok",
        tmpdir="/scratch/l-1",
        traceparent=_TRACEPARENT,
    )


def _identity_env() -> dict[str, str]:
    return build_identity_env(_preamble(), "ch_1", "sess_1", AllowlistedEnv.of(()), elicitation=True)


def test_every_identity_name_is_injected_under_both_spellings_with_one_value() -> None:
    env = _identity_env()

    for name in IDENTITY_NAMES:
        assert env[name.current] == env[name.deprecated], name.current
    assert env["WR_WORKER_URL"] == env["BLIZZARD_RUNNER_URL"] == "http://127.0.0.1:8431/runners/rn_1"
    assert env["WR_ENV_WORKDIRS"] == "/ws/e1,/ws/e2"
    assert env["WR_ASK_CMD"] == env["BLIZZARD_RUNNER_ASK_CMD"] == "winter runner ask"


def test_both_trace_spellings_and_the_carrier_name_hold_one_trace_parent() -> None:
    env = _identity_env()

    assert {env["WR_TRACEPARENT"], env["BLIZZARD_TRACEPARENT"], env["TRACEPARENT"]} == {_TRACEPARENT}


def test_worker_env_refuses_both_spellings_of_every_identity_name() -> None:
    for name in IDENTITY_VARIABLES:
        assert worker_env_refusal(name) == "is written by the runner itself", name


@pytest.mark.parametrize("setting", _RUNNER_SETTINGS)
def test_no_filter_matches_a_runner_setting_by_its_wr_prefix(setting: str) -> None:
    assert worker_env_refusal(setting) is None
    assert ChildEnv(((setting, "v"),)).for_check().variables == {setting: "v"}
    assert bounded_takeover_env({setting: "v"}) == {}


def test_the_check_filter_drops_both_spellings_of_every_identity_name() -> None:
    env = ChildEnv((*((name, "v") for name in IDENTITY_VARIABLES), ("KEEP", "1")))

    assert env.for_check().variables == {"KEEP": "1"}


def test_takeover_forwards_both_spellings_of_every_identity_name_and_nothing_else() -> None:
    env = _identity_env()
    env.update(TERM="xterm", ANTHROPIC_API_KEY="secret", WR_URL="http://op")

    forwarded = bounded_takeover_env(env)

    assert set(forwarded) == (IDENTITY_VARIABLES | {"PATH", "HOME"}) & set(env)
    assert set(forwarded) >= IDENTITY_VARIABLES


def test_no_runner_secret_reaches_a_worker_check_or_takeover_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _RUNNER_SECRETS.items():
        monkeypatch.setenv(name, value)
    allowlisted = AllowlistedEnv.of(())
    # A check drops them even when the operator names them in the passthrough.
    named = AllowlistedEnv.of(tuple(_RUNNER_SECRETS))

    worker = build_identity_env(_preamble(), "ch_1", "sess_1", allowlisted)
    environments = {
        "worker": worker,
        "check": allowlisted.tool().for_check().variables,
        "named check": named.tool().for_check().variables,
        "takeover": bounded_takeover_env({**worker, **_RUNNER_SECRETS}),
    }

    for kind, env in environments.items():
        assert not set(_RUNNER_SECRETS) & set(env), kind
        assert not set(_RUNNER_SECRETS.values()) & set(env.values()), kind
