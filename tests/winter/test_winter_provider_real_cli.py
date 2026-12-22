"""Each winter workspace provider against its real ``winter`` CLI and git, over a minimal ``file://`` workspace.

The winter binding's own cases: the platform tiers run on the basic provider, so the only place the real CLI
drives an allocation is here. Local-only — see ``tests/winter/support.py`` for the gate."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.support.child_launch import inspection
from tests.winter.support import BINDINGS, WinterBinding, each_binding, winter_binding_gate
from winter_fleet.runner.environments.checks import CheckTarget
from winter_fleet.runner.environments.provider import EnvironmentPreparationError, WorktreeTarget

pytestmark = [pytest.mark.winter_binding, winter_binding_gate]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _git_out(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def _config(tmp_path: Path, repos: tuple[str, ...] = ("toy",)) -> str:
    """The ``.winter/config.toml`` over bare file:// origins with a main commit each."""
    entries: list[str] = ['main_branch = "main"']
    for name in repos:
        origin = tmp_path / "origins" / f"{name}.git"
        origin.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
        seed = tmp_path / "seeds" / name
        seed.mkdir(parents=True)
        _git(seed, "init", "-b", "main")
        _git(seed, "config", "user.email", "t@t")
        _git(seed, "config", "user.name", "t")
        (seed / "README.md").write_text(f"# {name}\n")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-m", "seed")
        _git(seed, "remote", "add", "origin", str(origin))
        _git(seed, "push", "origin", "main")
        entries.append(f'[[project_repository]]\nname = "{name}"\nurl = "file://{origin}"')

    return "\n\n".join(entries) + "\n"


@each_binding
def test_check_binding_uses_real_winter_worktree_and_full_origin(binding: WinterBinding, tmp_path: Path) -> None:
    workspace = binding.workspace(tmp_path, _config(tmp_path))
    provider = binding.over(workspace, ["e1"], spawn_root=str(workspace), inspection=inspection())
    acquired = provider.acquire("ch_check", 1, held_ids=[])[0]
    root = Path(acquired.workdir)
    repo = root / "toy"
    # Give the local fixture a forge identity after acquisition; inspection is offline.
    _git(repo, "remote", "set-url", "origin", "git@forge.example:group/toy.git")
    target = CheckTarget(WorktreeTarget("r", "toy", "group", "toy", "main", True), ("ssh://forge.example/group/toy",))
    assert provider.check_root("e1", None) == root
    assert provider.check_root("e1", target) == repo
    assert not provider.changed("e1", target)
    (repo / "new.txt").touch()
    assert provider.changed("e1", target)
    provider.release("e1")
    with pytest.raises(RuntimeError, match="held"):
        provider.check_root("e1", None)


@each_binding
def test_real_winter_acquire_returns_clean_worktree_and_resets(binding: WinterBinding, tmp_path: Path) -> None:
    workspace = binding.workspace(tmp_path, _config(tmp_path))

    provider = binding.over(workspace, ["e1"])
    acquired = provider.acquire("ch_1", 1, held_ids=[])
    assert len(acquired) == 1
    repo = Path(acquired[0].workdir) / "toy"
    assert (repo / "README.md").exists()  # a real, materialized worktree

    # Reset-on-acquire erases the previous tenant's dirt on the next acquire.
    (repo / "junk.txt").write_text("left behind")
    (repo / "README.md").write_text("dirtied")
    provider.acquire("ch_1", 1, held_ids=[])
    assert not (repo / "junk.txt").exists()
    assert (repo / "README.md").read_text() == "# toy\n"


@each_binding
@pytest.mark.parametrize("demand", [2, 4])
def test_real_winter_acquires_every_requested_environment(binding: WinterBinding, tmp_path: Path, demand: int) -> None:
    workspace = binding.workspace(tmp_path, _config(tmp_path))
    pool = [f"e{i}" for i in range(1, demand + 1)]
    provider = binding.over(workspace, pool)

    acquired = provider.acquire("ch_multi", demand, held_ids=[])

    assert {env.environment_id for env in acquired} == set(pool)
    assert len({env.workdir for env in acquired}) == demand
    for env in acquired:
        repo = Path(env.workdir) / "toy"
        assert (repo / "README.md").read_text() == "# toy\n"
        assert _git_out(repo, "status", "--porcelain").stdout.strip() == ""


@each_binding
def test_real_winter_acquire_recovers_stale_feature_branch_tracking(binding: WinterBinding, tmp_path: Path) -> None:
    """A previous tenant leaves one repo connected to a feature branch that exists only
    for it while its sibling sits unconnected — re-acquire must still
    succeed."""
    workspace = binding.workspace(tmp_path, _config(tmp_path, repos=("toy-a", "toy-b")))

    provider = binding.over(workspace, ["e1"])
    workdir = Path(provider.acquire("ch_1", 1, held_ids=[])[0].workdir)
    repo_a, repo_b = workdir / "toy-a", workdir / "toy-b"

    # The previous tenant: toy-a delivered from a feature branch (pushed, upstream set —
    # the ref exists only for toy-a); toy-b left unconnected, dirty, with untracked junk.
    _git(repo_a, "config", "user.email", "t@t")
    _git(repo_a, "config", "user.name", "t")
    _git(repo_a, "checkout", "-b", "fix/stale")
    (repo_a / "work.txt").write_text("wip")
    _git(repo_a, "add", "-A")
    _git(repo_a, "commit", "-m", "wip")
    _git(repo_a, "push", "-u", "origin", "fix/stale")
    (repo_b / "README.md").write_text("dirtied")
    (repo_b / "junk.txt").write_text("left behind")

    # Re-acquire must succeed.
    reacquired = provider.acquire("ch_2", 1, held_ids=[])
    assert Path(reacquired[0].workdir) == workdir

    for repo, readme in ((repo_a, "# toy-a\n"), (repo_b, "# toy-b\n")):
        # Disconnected: no worktree retains feature-branch upstream tracking.
        assert _git_out(repo, "rev-parse", "--abbrev-ref", "@{u}").returncode != 0
        # Forced to origin/main and clean: no dirty or untracked files survive.
        assert _git_out(repo, "status", "--porcelain").stdout.strip() == ""
        assert (repo / "README.md").read_text() == readme
    assert not (repo_a / "work.txt").exists()
    assert not (repo_b / "junk.txt").exists()


@each_binding
def test_real_winter_acquire_discards_what_a_previous_tenant_never_pushed(
    binding: WinterBinding, tmp_path: Path
) -> None:
    """The tenant left the environment's branch for another, with an unpublished commit and a staged change."""
    provider = binding.over(binding.workspace(tmp_path, _config(tmp_path)), ["e1"])
    repo = Path(provider.acquire("ch_1", 1, held_ids=[])[0].workdir) / "toy"
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    _git(repo, "switch", "-c", "stray")
    _git(repo, "commit", "--allow-empty", "-m", "never pushed")
    (repo / "staged.txt").write_text("staged")
    _git(repo, "add", "-A")

    provider.acquire("ch_2", 1, held_ids=[])

    assert _git_out(repo, "branch", "--show-current").stdout.strip() == "e1"
    assert _git_out(repo, "log", "--format=%s", "origin/main..HEAD").stdout == ""
    assert _git_out(repo, "status", "--porcelain").stdout == ""


def test_a_service_configuration_the_rust_cli_refuses_fails_the_acquire(tmp_path: Path) -> None:
    [binding] = (each for each in BINDINGS if each.provider == "winter-workspace")
    workspace = binding.workspace(tmp_path, _config(tmp_path))
    binding.over(workspace, ["e1"]).acquire("ch_1", 1, held_ids=[])
    removed_layout = workspace / ".winter" / "config" / "winter-service-process-compose"
    removed_layout.mkdir(parents=True)
    (removed_layout / "config.toml").write_text("services = []\n")

    with pytest.raises(EnvironmentPreparationError) as refused:
        # A second provider, since each reads the workspace's service configuration once.
        binding.over(workspace, ["e1"]).acquire("ch_2", 1, held_ids=[])

    assert refused.value.step == "service-down"
    assert "a layout that is no longer read; move the directory" in str(refused.value)
