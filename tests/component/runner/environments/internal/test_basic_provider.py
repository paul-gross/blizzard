"""Real git worktrees in an ordinary folder; no winter CLI or workspace config."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.support.basic_provider import git
from tests.support.child_launch import env_git, inspection, workspace_launch
from tests.support.config_inputs import init_host
from tests.support.host_files import declare_test_workspace, load_runner_config
from winter_fleet.runner.environments.factory import build_workspace_provider
from winter_fleet.runner.environments.internal.basic_provider import BasicWorkspaceProvider
from winter_fleet.runner.environments.internal.git import EnvGitError
from winter_fleet.runner.environments.provider import (
    EnvironmentPreparationError,
    TargetBranchMissingError,
    TargetUnmatchedError,
    WorkspaceAcquisitionError,
    WorkspaceRepo,
    WorktreeTarget,
)


def origin(tmp_path: Path) -> WorkspaceRepo:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-b", "main")
    git(seed, "config", "user.name", "Test")
    git(seed, "config", "user.email", "test@example.com")
    (seed / "README.md").write_text("base\n")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "base")
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "origin", "main")
    return WorkspaceRepo("toy", str(bare))


def test_restart_checks_acquired_worktrees_even_after_config_change(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=[repo], git=env_git(), inspection=inspection())
    env = provider.acquire("chunk", 1, [])[0]
    directory = Path(env.workdir) / repo.name
    directory.rename(tmp_path / "old")
    shutil.copytree(tmp_path / "old", directory)
    restarted = BasicWorkspaceProvider(str(workspace), repos=[], git=env_git(), inspection=inspection())
    with pytest.raises(RuntimeError, match="replaced"):
        restarted.check_root("chunk", None)
    provider.release("chunk")
    provider.acquire("chunk", 1, [])
    assert restarted.check_root("chunk", None) == Path(env.workdir)


def test_scaffolded_runner_uses_an_ordinary_directory_without_winter(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    runtime = tmp_path / "runner"
    init_host(runtime)
    init_host(runtime)  # the unedited scaffold is safe to reconcile
    declare_test_workspace(runtime, repos=(repo,))
    config = load_runner_config(runtime)
    provider = build_workspace_provider(config.home_workspace.settings(config.root), launch=workspace_launch())

    assert config.home_workspace.provider == "basic"
    assert isinstance(provider, BasicWorkspaceProvider)
    acquired = provider.acquire("01JFULLCHUNK", 1, [])
    assert (Path(acquired[0].workdir) / "toy" / "README.md").read_text() == "base\n"
    assert not (runtime / "workspace" / ".winter").exists()


def test_acquire_release_and_reacquire_are_clean_and_manifest_scoped(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git())
    first, second = provider.acquire("01JFULLCHUNK", 2, [])
    assert first.environment_id == "01JFULLCHUNK"
    assert second.environment_id == "01JFULLCHUNK--2"
    assert (workspace / "projects" / "toy").is_dir()
    assert (Path(first.workdir) / "toy" / "README.md").read_text() == "base\n"
    assert provider.repos(first.environment_id)[0].origin_url == repo.url
    assert provider.repos(first.environment_id)[0].relpath == "toy"
    assert provider.repos("unknown") == []

    provider.release(first.environment_id)
    assert provider.repos(first.environment_id) == []
    (Path(first.workdir) / "toy" / "README.md").write_text("dirty\n")
    (Path(first.workdir) / "toy" / "untracked").write_text("dirt")
    # The other environment survives and its path is never reallocated.
    again = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git()).acquire(
        "01JFULLCHUNK", 1, [second.environment_id]
    )
    assert again[0].environment_id == first.environment_id
    assert (Path(first.workdir) / "toy" / "README.md").read_text() == "base\n"
    assert not (Path(first.workdir) / "toy" / "untracked").exists()

    provider.release(second.environment_id)
    survivor = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git()).acquire(
        "01JFULLCHUNK", 1, [first.environment_id]
    )
    assert survivor[0].environment_id == second.environment_id


def test_reacquire_removes_worktrees_no_longer_configured(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    old_repo = WorkspaceRepo("old", repo.url)
    workspace = tmp_path / "ordinary"
    first = BasicWorkspaceProvider(str(workspace), repos=(repo, old_repo), git=env_git())
    env = first.acquire("chunk", 1, [])[0]
    assert (Path(env.workdir) / "old" / "README.md").exists()
    first.release(env.environment_id)

    current = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git())
    current.acquire("chunk", 1, [])

    assert not (Path(env.workdir) / "old").exists()
    assert [binding.name for binding in current.repos(env.environment_id)] == ["toy"]
    assert (
        "worktree " + str(Path(env.workdir) / "old")
        not in subprocess.run(
            ["git", "-C", str(workspace / "projects" / "old"), "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )


def test_held_manifest_survives_a_repo_config_change(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    old_repo = WorkspaceRepo("old", repo.url)
    held: list[str] = []
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo, old_repo), held_ids=lambda: held, git=env_git())
    env = provider.acquire("chunk", 1, [])[0]
    held.append(env.environment_id)
    assert not (Path(env.workdir) / ".blizzard-manifests").exists()
    assert (workspace / ".blizzard-manifests" / "chunk.json").is_file()

    restarted = BasicWorkspaceProvider(str(workspace), repos=(repo,), held_ids=lambda: held, git=env_git())
    (Path(env.workdir) / ".blizzard-repos.json").write_text('[{"name": "old", "url": "file:///forged"}]')

    assert {binding.name: binding.origin_url for binding in restarted.repos(env.environment_id)} == {
        "toy": repo.url,
        "old": old_repo.url,
    }
    held.clear()
    assert restarted.repos(env.environment_id) == []


def test_reacquire_replaces_unregistered_worktree_directory(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git())
    env = provider.acquire("chunk", 1, [])[0]
    provider.release(env.environment_id)
    worktree = Path(env.workdir) / "toy"
    git(workspace / "projects" / "toy", "worktree", "remove", "--force", str(worktree))
    worktree.mkdir()
    (worktree / "orphan").write_text("stale")

    reacquired = provider.acquire("chunk", 1, [])

    assert reacquired[0].environment_id == env.environment_id
    assert (worktree / "README.md").read_text() == "base\n"
    assert not (worktree / "orphan").exists()


def test_cap_evicts_only_released_and_refuses_without_partial_allocation(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), max_environments=2, git=env_git())
    first, second = provider.acquire("chunk", 2, [])
    with pytest.raises(WorkspaceAcquisitionError, match="cap 2"):
        provider.acquire("other", 1, [first.environment_id, second.environment_id])
    assert not (workspace / "other").exists()
    provider.release(first.environment_id)
    next_env = provider.acquire("other", 1, [second.environment_id])[0]
    assert not Path(first.workdir).exists()
    assert Path(second.workdir).exists()
    assert Path(next_env.workdir).exists()


def test_manifest_follows_store_fact_across_both_interrupted_release_orders(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    held: list[str] = []
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), held_ids=lambda: held, git=env_git())
    env = provider.acquire("chunk", 1, [])[0]
    held.append(env.environment_id)
    provider.release(env.environment_id)  # provider-side release precedes the store write
    assert provider.repos(env.environment_id)
    held.clear()
    assert provider.repos(env.environment_id) == []

    held.append(env.environment_id)
    restarted = BasicWorkspaceProvider(str(workspace), repos=(repo,), held_ids=lambda: held, git=env_git())
    assert restarted.repos(env.environment_id)
    held.clear()  # store-side release precedes provider.release
    assert restarted.repos(env.environment_id) == []


def test_suffix_cannot_take_another_chunks_full_identifier(tmp_path: Path) -> None:
    repo = origin(tmp_path)
    provider = BasicWorkspaceProvider(str(tmp_path / "ordinary"), repos=(repo,), git=env_git())
    other = provider.acquire("chunk--2", 1, [])[0]
    first, second = provider.acquire("chunk", 2, [other.environment_id])
    assert first.environment_id == "chunk"
    assert second.environment_id == "chunk--3"
    assert (Path(other.workdir) / "toy" / "README.md").read_text() == "base\n"


def test_failed_clone_does_not_leave_a_partial_environment(tmp_path: Path) -> None:
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(
        str(workspace), repos=(origin(tmp_path), WorkspaceRepo("missing", str(tmp_path / "missing.git"))), git=env_git()
    )
    with pytest.raises(EnvironmentPreparationError) as caught:
        provider.acquire("chunk", 2, [])
    assert caught.value.step == "git-worktree"
    assert not (workspace / "chunk").exists()
    assert not (workspace / "chunk--2").exists()


_INJECTED_URL = "file:///toy.git"


class _FailingGit:
    """A git double that reports the expected origin, then fails `fetch` — the mid-preparation failure."""

    def capture(self, cwd: Path, *args: str) -> str:
        if args[0] == "fetch":
            raise EnvGitError("git fetch failed: injected")
        return _INJECTED_URL


def test_an_injected_git_failure_mid_preparation_leaves_no_partial_environment(tmp_path: Path) -> None:
    workspace = tmp_path / "ordinary"
    (workspace / "projects" / "toy" / ".git").mkdir(parents=True)
    repo = WorkspaceRepo("toy", _INJECTED_URL)
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=_FailingGit())
    with pytest.raises(EnvironmentPreparationError) as caught:
        provider.acquire("chunk", 1, [])
    assert caught.value.step == "git-worktree"
    assert "injected" in str(caught.value)
    assert not (workspace / "chunk").exists()


def _owned_origin(tmp_path: Path, *, branches: tuple[str, ...]) -> WorkspaceRepo:
    """An origin at ``…/acme/toy.git``, addressed so its URL names ``acme/toy``, with ``main`` and ``branches`` each
    holding a ``BRANCH`` file naming itself."""
    bare = tmp_path / "acme" / "toy.git"
    bare.parent.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    seed = tmp_path / "owned-seed"
    seed.mkdir()
    git(seed, "init", "-b", "main")
    git(seed, "config", "user.name", "Test")
    git(seed, "config", "user.email", "test@example.com")
    git(seed, "remote", "add", "origin", str(bare))
    for branch in ("main", *branches):
        if branch != "main":
            git(seed, "checkout", "-b", branch, "main")
        (seed / "BRANCH").write_text(f"{branch}\n")
        git(seed, "add", ".")
        git(seed, "commit", "-m", branch)
        git(seed, "push", "origin", branch)
        git(seed, "checkout", "main")
    return WorkspaceRepo("toy", f"file://localhost{bare}")


def _target(branch: str, *, repo: str = "toy", inherited: bool = False) -> WorktreeTarget:
    return WorktreeTarget(
        repository_id=f"repo_{repo}",
        repository_slug=repo,
        owner="acme",
        repo=repo,
        base_branch=branch,
        inherited=inherited,
    )


def test_a_targeted_repository_starts_on_its_target_and_the_next_acquire_on_the_base(tmp_path: Path) -> None:
    repo = _owned_origin(tmp_path, branches=("rust-rewrite",))
    provider = BasicWorkspaceProvider(str(tmp_path / "ordinary"), repos=(repo,), git=env_git())

    (targeted,) = provider.acquire("01JFULLCHUNK", 1, [], targets=[_target("rust-rewrite")])
    on_target = (Path(targeted.workdir) / "toy" / "BRANCH").read_text()
    provider.release(targeted.environment_id)
    (untargeted,) = provider.acquire("01JFULLCHUNK", 1, [])

    assert on_target == "rust-rewrite\n"
    assert (Path(untargeted.workdir) / "toy" / "BRANCH").read_text() == "main\n"


def test_a_target_branch_absent_on_origin_fails_the_acquire_naming_repository_and_branch(tmp_path: Path) -> None:
    repo = _owned_origin(tmp_path, branches=())
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git())

    with pytest.raises(TargetBranchMissingError) as excinfo:
        provider.acquire("01JFULLCHUNK", 1, [], targets=[_target("gone")])

    assert "acme/toy" in str(excinfo.value)
    assert "'gone'" in str(excinfo.value)
    assert not (workspace / "01JFULLCHUNK").exists(), "no partial environment is left behind"


def test_an_override_target_matching_no_workspace_repo_fails_the_acquire(tmp_path: Path) -> None:
    repo = _owned_origin(tmp_path, branches=("rust-rewrite",))
    workspace = tmp_path / "ordinary"
    provider = BasicWorkspaceProvider(str(workspace), repos=(repo,), git=env_git())

    with pytest.raises(TargetUnmatchedError) as excinfo:
        provider.acquire("01JFULLCHUNK", 1, [], targets=[_target("rust-rewrite", repo="other")])

    assert "acme/other" in str(excinfo.value)
    assert "'rust-rewrite'" in str(excinfo.value)
    assert not (workspace / "01JFULLCHUNK").exists(), "no partial environment is left behind"


def test_an_inherited_target_matching_no_workspace_repo_starts_on_the_base(tmp_path: Path) -> None:
    repo = _owned_origin(tmp_path, branches=())
    provider = BasicWorkspaceProvider(str(tmp_path / "ordinary"), repos=(repo,), git=env_git())

    (acquired,) = provider.acquire("01JFULLCHUNK", 1, [], targets=[_target("main", repo="other", inherited=True)])

    assert (Path(acquired.workdir) / "toy" / "BRANCH").read_text() == "main\n"
