"""Check children run only in live bindings, with a tool's environment."""

from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest

from tests.support.check_fixtures import TARGET, git, init, winter
from tests.support.child_launch import CHECKS, CHILDREN, supervisor_for, tool_env
from tests.support.runner_fakes import FakeHub
from winter_fleet.runner.environments.checks import check_root, run_check
from winter_fleet.runner.environments.factory import WorkspaceLaunch, check_inspection
from winter_fleet.runner.environments.repository import EnvBinding, IdentifiedBinding
from winter_fleet.runner.hub.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.runner.lifecycle.shell_worker import ShellWorker
from winter_fleet.runner.process.check_supervisor import CheckSupervisor
from winter_fleet.runner.process.child_env import AllowlistedEnv, ToolProfileHolder
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs


def test_workspace_tools_reach_standalone_and_attempt_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "one"
    root.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    tool = tools / "configured-check-tool"
    tool.write_text('#!/bin/sh\nprintf "%s" "$TOOL_SETTING"\nenv | grep do-not-inherit || :\n')
    tool.chmod(0o755)
    profile = ToolProfileHolder(tool_env())
    provider = winter(tmp_path, inspection=check_inspection(WorkspaceLaunch(CHILDREN, profile)))
    secrets = ("BLIZZARD_ROUTE_TOKEN", "BZ_HUB_TOKEN", "BLIZZARD_LEASE_TOKEN", "ANTHROPIC_API_KEY")
    for name in secrets:
        monkeypatch.setenv(name, "do-not-inherit")
    monkeypatch.setenv("TOOL_SETTING", "configured")
    # A retained provider takes the current host profile, not its construction-time snapshot.
    profile.hold(AllowlistedEnv.of(("TOOL_SETTING", *secrets), path_prepend=(str(tools),)).tool())
    with CheckSupervisor(CHECKS.channel(tmp_path / "proof", profile)) as supervisor:
        supervisor.start()
        result = provider.run_check("one", None, tool.name, 3, Event(), supervisor)
        supervisor.finish()
    assert result.exit_code == 0 and result.stdout.text == "configured"

    hub = FakeHub()
    write = Candidate("first", f"{tool.name} > evidence", "always", None, (), None)
    barrier = Candidate("second", "exit 0", "always", None, (), None)
    hub.check_plans["ch"] = Plan("project", (write, barrier), 3)
    binding = EnvBinding("ch", "one", str(root), datetime.now(UTC), "ws", "project")
    worker = ShellWorker(
        IdentifiedBinding(1, binding),
        provider,
        PlanRequest("route-secret", "lease_abc123", 1, "node"),
        WorkerScratchDirs(str(tmp_path / "scratch")),
        "route",
        CHECKS,
        lambda: False,
    )
    worker.start(hub)
    try:
        assert worker.ready.wait(5), worker.failure
        worker.permit()
        assert worker.ready.wait(5), worker.failure
        assert (root / "evidence").read_text() == "configured"
    finally:
        worker.stop()
        assert worker.done.wait(10)
    assert not worker.unproven


def test_no_identity_credentials_or_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BLIZZARD_ROUTE_TOKEN", "BLIZZARD_HUB_TOKEN", "BLIZZARD_LEASE_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "do-not-inherit")
    repo = tmp_path / "one" / "local"
    init(repo)
    with supervisor_for(tmp_path / "receipt") as supervisor:
        supervisor.start()
        result = run_check(
            winter(tmp_path, "local"), "one", TARGET, "read line && exit 1; pwd; env", 3, Event(), supervisor
        )
        supervisor.finish()
    assert result.exit_code == 0
    assert result.stdout.text.startswith(f"{repo}\n")
    assert "do-not-inherit" not in result.stdout.text


@pytest.mark.parametrize("replace", ["origin", "directory"])
def test_revalidate_after_preflight(tmp_path: Path, replace: str) -> None:
    repo = tmp_path / "one" / "local"
    init(repo)
    provider = winter(tmp_path, "local")
    assert check_root(provider, "one", TARGET) == repo
    if replace == "origin":
        git(repo, "remote", "set-url", "origin", "ssh://other/prefix/org/repo")
    else:
        repo.rename(tmp_path / "old")
        init(repo)
    with supervisor_for(tmp_path / "receipt") as supervisor, pytest.raises(RuntimeError, match=r"mismatch|replaced"):
        run_check(provider, "one", TARGET, "touch bad", 1, Event(), supervisor)
    assert not (repo / "bad").exists()
