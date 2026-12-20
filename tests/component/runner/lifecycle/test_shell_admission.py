"""Only a capable binding can fill from a shell offer while model work is throttled."""

from pathlib import Path

import pytest

from tests.support.child_launch import CHECKS, env_git, inspection
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_store,
)
from tests.support.winter_provider_fakes import FakeGit, FakeWinter
from winter_fleet.runner.environments.internal.basic_provider import BasicWorkspaceProvider
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider
from winter_fleet.runner.environments.workspaces import WorkspaceEntry, WorkspaceRegistry
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import ClaimConflict, QueueEntry, RouteClaimOutcome
from winter_fleet.runner.lifecycle.fill import BindingFill
from winter_fleet.runner.lifecycle.registration import Registration, shell_capable


def test_provider_and_supervisor_must_both_support_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspaces = WorkspaceRegistry(
        [
            WorkspaceEntry(
                "basic",
                BasicWorkspaceProvider(str(tmp_path), repos=(), git=env_git(), inspection=inspection()),
                spawn_root="",
            ),
            WorkspaceEntry(
                "winter",
                WinterWorkspaceProvider(
                    str(tmp_path), env_pool=["env"], winter=FakeWinter(), git=FakeGit(), inspection=inspection()
                ),
                spawn_root="",
            ),
            WorkspaceEntry("old", FakeProvider({}), spawn_root=""),
        ]
    )
    monkeypatch.setattr(CHECKS, "supported", lambda: False)
    assert not shell_capable(workspaces, ("winter", "basic"), CHECKS)
    monkeypatch.setattr(CHECKS, "supported", lambda: True)
    assert shell_capable(workspaces, ("winter", "basic"), CHECKS)
    assert not shell_capable(workspaces, ("basic", "old"), CHECKS)
    assert not shell_capable(workspaces, ("missing",), CHECKS)


def test_shell_fill_without_model_quota_registers_peeks_and_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(CHECKS, "supported", lambda: True)
    hub = FakeHub()
    ctx = make_context(
        make_store(f"sqlite:///{tmp_path / 'runner.db'}"),
        hub=hub,
        provider=WinterWorkspaceProvider(
            str(tmp_path), env_pool=["env"], winter=FakeWinter(), git=FakeGit(), inspection=inspection()
        ),
        harness=FakeHarness(handle=WorkerHandle("session", 100, "started", 100), verdict="pass"),
        probe=FakeProbe(),
    )
    Registration(ctx).run()
    assert hub.registered_shell_checks == [True]
    hub.narrows_peek = False  # A previous hub ignores the new filter.
    hub.queue = [QueueEntry("agent", "gr", 0, project_id="project-fixture")]
    BindingFill(ctx).fill(shell_only=True)
    assert not hub.claims
    assert hub.peek_queue_calls == 1
    hub.narrows_peek = True
    hub.queue.append(QueueEntry("shell", "mixed", 1, shell_node=True))
    hub.claim_outcome = RouteClaimOutcome(conflict=ClaimConflict("shell", "other"))
    BindingFill(ctx).fill(shell_only=True)
    assert hub.peek_queue_calls == 2
    request = hub.peek_queue_requests[-1]
    assert request.shell_checks and request.shell_only
    assert request.capabilities and request.capabilities == list(hub.registered_capabilities[-1])
    assert [(claim.chunk_id, claim.shell_checks) for claim in hub.claims] == [("shell", True)]
