"""What each kind of process a step launches holds of the fleet mark and the hub access names, and what a takeover does
not hold (unit tier)."""

from __future__ import annotations

import pytest

from tests.support.runner_fakes import fleet_flags
from winter_fleet.foundation.fleet_session import HUB_ACCESS_VARIABLES, is_fleet_session, person_session
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerPreamble
from winter_fleet.runner.harness.harness_shared import build_identity_env, captured_environment
from winter_fleet.runner.harness.session_settings import SessionSettings
from winter_fleet.runner.lifecycle.takeover import bounded_takeover_env
from winter_fleet.runner.process.child_env import AllowlistedEnv, StepToolProfile

#: Written out rather than read from the code, so a name dropped there fails here.
REMOVED = ("WH_TOKEN", "WH_URL", "WH_TENANT", "BZ_HUB_URL", "BZ_HUB_TENANT")
_PREAMBLE = WorkerPreamble([AcquiredEnvironment("e1", "/ws/e1")], "lease_1", "http://127.0.0.1:8431", lease_token="tok")


@pytest.fixture(params=["inherited", "overlay"])
def allowlisted(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> AllowlistedEnv:
    """An allowlist that hands a child every removed name, through the passthrough or the worker-only layer."""
    stated = dict.fromkeys(REMOVED, "stated")
    if request.param == "overlay":
        for name in REMOVED:
            monkeypatch.delenv(name, raising=False)
        return AllowlistedEnv.of((), values={**stated, "KEPT": "1"})
    for name, value in {**stated, "KEPT": "1"}.items():
        monkeypatch.setenv(name, value)
    return AllowlistedEnv.of((*REMOVED, "KEPT"))


def _settings(allowlisted: AllowlistedEnv, *, marked: bool) -> SessionSettings:
    return SessionSettings(None, None, None, environment=captured_environment(allowlisted)).for_step(marked=marked)


def _session_env(settings: SessionSettings, *, elicitation: bool = False) -> dict[str, str]:
    identity = build_identity_env(_PREAMBLE, "ch_1", "sess_1", settings.environment, elicitation=elicitation)
    return settings.environment.worker(identity).variables


def test_the_removed_names_are_the_hub_credential_and_address_in_every_spelling() -> None:
    assert frozenset(REMOVED) == HUB_ACCESS_VARIABLES


@pytest.mark.parametrize("kind", ["worker", "judge", "resumed"])
def test_a_marked_session_holds_the_mark_and_no_hub_access(allowlisted: AllowlistedEnv, kind: str) -> None:
    settings = _settings(allowlisted, marked=True)
    if kind == "resumed":
        origin = _settings(allowlisted, marked=False)
        settings = _settings(allowlisted, marked=False).resumed(origin, "/root").for_step(marked=True)

    env = _session_env(settings, elicitation=kind == "judge")

    assert env["WR_FLEET"] == "1" and is_fleet_session(env)
    assert not set(REMOVED) & set(env)
    assert (env["KEPT"], env["WR_LEASE_TOKEN"], env["WR_WORKER_URL"]) == ("1", "tok", "http://127.0.0.1:8431")


def test_an_unmarked_session_keeps_the_environment_it_was_built_with(allowlisted: AllowlistedEnv) -> None:
    env = _session_env(_settings(allowlisted, marked=False))

    assert "WR_FLEET" not in env
    assert {name: env[name] for name in REMOVED} == dict.fromkeys(REMOVED, "stated")


@pytest.mark.parametrize("shell_step", [False, True], ids=["inline-check", "shell-step"])
def test_a_check_is_marked_and_holds_no_hub_access(monkeypatch: pytest.MonkeyPatch, shell_step: bool) -> None:
    for name in (*REMOVED, "KEPT"):
        monkeypatch.setenv(name, "stated")
    tool = AllowlistedEnv.of((*REMOVED, "KEPT")).tool()
    flags = fleet_flags(agent_access=False)
    profile = StepToolProfile(tool, flags.marks_sessions)

    def launched() -> dict[str, str]:
        env = profile.current()
        return (env.for_check() if shell_step else env).variables

    assert launched() == (tool.for_check() if shell_step else tool).variables
    flags.apply_fleet_answer({"agent-access": True})
    env = launched()
    assert env["WR_FLEET"] == "1" and env["KEPT"] == "stated"
    assert not set(REMOVED) & set(env)


def test_a_takeover_holds_neither_the_mark_nor_any_hub_access(allowlisted: AllowlistedEnv) -> None:
    for marked in (True, False):
        forwarded = bounded_takeover_env(_session_env(_settings(allowlisted, marked=marked)))
        assert forwarded["WR_LEASE_ID"] == "lease_1"
        assert not {"WR_FLEET", *REMOVED} & set(forwarded)


def test_a_person_keeps_their_own_address_and_loses_only_the_mark_and_the_credential() -> None:
    shell = {"WR_FLEET": "1", "WH_TOKEN": "fleet", "WH_URL": "https://hub.example", "PATH": "/usr/bin"}

    assert person_session(shell) == {"WH_URL": "https://hub.example", "PATH": "/usr/bin"}
