"""The host's workspace registry — each declared workspace by id, and what a lease reads through it.

A lease reaches its workspace through the id its binding row names; a row naming none, or one the host does not
declare, resolves to no provider, an empty spawn root and no prompt."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from tests.support.child_launch import workspace_launch
from tests.support.runner_fakes import FakeProvider
from winter_fleet.runner.composition import bound_spawn_roots
from winter_fleet.runner.config import HostWorkspace, ProjectBinding, RunnerConfig
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.environments.workspaces import (
    HostWorkspaces,
    WorkspaceEntry,
    WorkspaceRegistry,
    held_workspace_id,
    home_workspace_id,
)
from winter_fleet.runner.host_records_live import build_workspaces


def _registry() -> WorkspaceRegistry:
    return WorkspaceRegistry(
        [
            WorkspaceEntry("ws_a", FakeProvider({"e1": "/a/e1"}), spawn_root="/a", prompt="A prose"),
            WorkspaceEntry("ws_b", FakeProvider({"e1": "/b/e1"}), spawn_root="", prompt="B prose"),
        ]
    )


def test_each_workspace_answers_its_own_provider_spawn_root_and_prompt() -> None:
    registry = _registry()

    assert registry.ids() == ("ws_a", "ws_b")
    assert (registry.spawn_root("ws_a"), registry.prompt("ws_a")) == ("/a", "A prose")
    assert (registry.spawn_root("ws_b"), registry.prompt("ws_b")) == ("", "B prose")
    assert registry.environment_workdirs() == {"ws_a": {"e1": "/a/e1"}, "ws_b": {"e1": "/b/e1"}}
    provider_b = registry.provider("ws_b")
    assert provider_b is not None and provider_b.environment_workdirs() == {"e1": "/b/e1"}


@pytest.mark.parametrize("workspace_id", [None, "ws_undeclared"])
def test_no_workspace_or_an_undeclared_one_resolves_to_nothing(workspace_id: str | None) -> None:
    registry = _registry()

    assert registry.provider(workspace_id) is None
    assert registry.spawn_root(workspace_id) == ""
    assert registry.prompt(workspace_id) == ""


def test_the_home_workspace_is_the_first_bound_else_the_hosts_first() -> None:
    registry = _registry()

    assert registry.home(("ws_b", "ws_a")) == "ws_b"
    assert registry.home(()) == "ws_a"
    assert home_workspace_id((), ("ws_x",)) == "ws_x"


def test_the_home_workspace_skips_a_bound_id_the_host_does_not_declare() -> None:
    registry = _registry()

    assert registry.home(("ws_undeclared", "ws_b")) == "ws_b"
    assert registry.home(("ws_undeclared",)) == "ws_a"


@pytest.mark.parametrize(
    ("held", "bound", "expected"),
    [
        ("ws_a", ("ws_b",), "ws_a"),
        (None, ("ws_b",), "ws_b"),
        ("ws_undeclared", ("ws_b",), "ws_b"),
        ("ws_undeclared", ("ws_undeclared",), "ws_a"),
        (None, (), "ws_a"),
    ],
)
def test_a_held_row_resolves_to_its_declared_workspace_else_the_runners_home(
    held: str | None, bound: tuple[str, ...], expected: str
) -> None:
    assert _registry().held(held, bound) == expected
    assert held_workspace_id(held, bound, ("ws_a", "ws_b")) == expected


def test_the_try_lock_is_reentrant_and_never_waits_on_another_thread() -> None:
    registry = _registry()
    outcome: list[bool] = []

    def other_thread() -> None:
        with registry.try_acquisition_lock("ws_a") as taken:
            outcome.append(taken)
        with registry.try_acquisition_lock("ws_b") as taken:
            outcome.append(taken)

    with registry.try_acquisition_lock("ws_a") as outer, registry.try_acquisition_lock("ws_a") as inner:
        assert outer and inner
        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join(5)
    assert outcome == [False, True]  # held workspace refused, the other workspace free
    with registry.try_acquisition_lock("ws_a") as taken:
        assert taken  # released once the holder leaves


def test_a_registry_with_no_workspace_serves_no_binding() -> None:
    registry = WorkspaceRegistry([])

    assert registry.ids() == ()
    assert registry.acquisition_provider("ws_a") is None
    assert registry.home(("ws_a",)) == "ws_a"
    assert registry.home(()) == ""


def test_a_retired_workspace_serves_what_it_holds_and_takes_no_acquisition() -> None:
    retired = FakeProvider({"e1": "/r/e1"})
    registry = WorkspaceRegistry(
        [WorkspaceEntry("ws_a", FakeProvider({"e1": "/a/e1"}), spawn_root="/a")],
        retired=[WorkspaceEntry("ws_r", retired, spawn_root="/r", prompt="R prose")],
    )

    assert registry.ids() == ("ws_a",)
    assert registry.provider("ws_r") is retired
    assert registry.acquisition_provider("ws_r") is None
    assert (registry.spawn_root("ws_r"), registry.prompt("ws_r")) == ("/r", "R prose")
    assert registry.held("ws_r", ("ws_a",)) == "ws_r"
    assert registry.environment_workdirs()["ws_r"] == {"e1": "/r/e1"}


def test_every_registry_built_over_the_hosts_locks_takes_one_lock_per_workspace() -> None:
    holder = HostWorkspaces()
    first = WorkspaceRegistry([WorkspaceEntry("ws_a", FakeProvider({}), spawn_root="")], locks=holder.locks)
    holder.set(first)
    taken: list[bool] = []
    with holder.try_acquisition_lock("ws_a") as held:
        assert held
        holder.set(WorkspaceRegistry([WorkspaceEntry("ws_a", FakeProvider({}), spawn_root="")], locks=holder.locks))
        thread = threading.Thread(target=lambda: taken.append(_try(holder, "ws_a")))
        thread.start()
        thread.join(5)
    assert taken == [False]
    assert holder.current() is not first


def test_a_registry_built_over_other_locks_is_refused() -> None:
    holder = HostWorkspaces()
    with pytest.raises(ValueError, match="acquisition locks"):
        holder.set(WorkspaceRegistry([WorkspaceEntry("ws_a", FakeProvider({}), spawn_root="")]))


def _try(holder: HostWorkspaces, workspace_id: str) -> bool:
    with holder.try_acquisition_lock(workspace_id) as taken:
        return taken


def test_the_host_builds_one_provider_per_workspace_and_resolves_each_prompt(tmp_path: Path) -> None:
    (tmp_path / "b.md").write_text("B from file")
    registry = build_workspaces(
        (
            HostWorkspace("ws_a", root=str(tmp_path / "a"), envs=("e1",), prompt="A inline"),
            HostWorkspace("ws_b", root=str(tmp_path / "b"), envs=("e1",), prompt_file="b.md"),
        ),
        tmp_path,
        launch=workspace_launch(),
    )

    assert registry.ids() == ("ws_a", "ws_b")
    assert (registry.spawn_root("ws_a"), registry.spawn_root("ws_b")) == (str(tmp_path / "a"), str(tmp_path / "b"))
    assert (registry.prompt("ws_a"), registry.prompt("ws_b")) == ("A inline", "B from file")
    assert registry.provider("ws_a") is not registry.provider("ws_b")


def test_a_missing_workspace_prompt_file_fails_the_build(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="prompt_file does not exist"):
        build_workspaces((HostWorkspace("ws_a", prompt_file="absent.md"),), tmp_path, launch=workspace_launch())


def test_a_runner_is_addressed_by_the_first_workspace_its_bindings_name(tmp_path: Path) -> None:
    workspaces = (HostWorkspace("ws_a", root=str(tmp_path / "a")), HostWorkspace("ws_b", root=str(tmp_path / "b")))
    unbound = RunnerConfig(root=tmp_path, db_url="sqlite://", workspaces=workspaces)
    bound_to_b = RunnerConfig(
        root=tmp_path, db_url="sqlite://", workspaces=workspaces, bindings=(ProjectBinding("pr_1", "ws_b"),)
    )

    assert unbound.home_workspace.id == "ws_a"
    assert bound_to_b.home_workspace.id == "ws_b"
    assert bound_to_b.bound_workspaces == (workspaces[1],)
    registry = build_workspaces(workspaces, tmp_path, launch=workspace_launch())
    assert bound_spawn_roots(bound_to_b, registry) == (str(tmp_path / "b"),)
    assert bound_spawn_roots(unbound, registry) == (str(tmp_path / "a"),)


def test_a_runners_home_skips_a_bound_workspace_the_host_does_not_declare(tmp_path: Path) -> None:
    workspaces = (HostWorkspace("ws_a", root=str(tmp_path / "a")), HostWorkspace("ws_b", root=str(tmp_path / "b")))
    config = RunnerConfig(
        root=tmp_path,
        db_url="sqlite://",
        workspaces=workspaces,
        bindings=(ProjectBinding("pr_1", "ws_gone"), ProjectBinding("pr_2", "ws_b")),
    )

    assert config.bound_workspace_ids == ("ws_gone", "ws_b")
    assert config.home_workspace.id == "ws_b"
