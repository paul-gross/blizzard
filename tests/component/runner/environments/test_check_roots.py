"""Selection must fail closed even where Git itself reports success."""

import json
import os
from pathlib import Path

import pytest

from tests.support.check_fixtures import ORIGIN, TARGET, git, init, winter
from tests.support.child_launch import CHILDREN, env_git, inspection, tool_env
from winter_fleet.runner.environments.factory import WorkspaceLaunch, check_inspection
from winter_fleet.runner.environments.internal.basic_provider import BasicWorkspaceProvider
from winter_fleet.runner.environments.provider import WorkspaceRepo


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "one" / "local"
    init(path)
    return path


@pytest.mark.parametrize(
    "other",
    ["git@other.example:prefix/org/repo", "https://forge.example/org/repo", "ssh://forge.example:23/prefix/org/repo"],
)
def test_full_forge_endpoint(repo: Path, tmp_path: Path, other: str) -> None:
    init(repo.parent / "other", other)
    (tmp_path / "two").mkdir()
    provider = winter(tmp_path, "other", "local")
    assert provider.check_root("one", TARGET) == repo
    with pytest.raises(RuntimeError, match="missing"):
        winter(tmp_path, "other", restart=True).check_root("one", TARGET)
    assert provider.check_root("one", None) == repo.parent
    assert provider.check_root("two", None) == tmp_path / "two"


def test_duplicate_or_escaped_binding(repo: Path, tmp_path: Path) -> None:
    init(repo.parent / "duplicate", "https://user@FORGE.example:443/prefix/org/repo.git")
    with pytest.raises(RuntimeError, match="ambiguous"):
        winter(tmp_path, "local", "duplicate").check_root("one", TARGET)
    repo.rename(tmp_path / "outside")
    repo.symlink_to(tmp_path / "outside")
    with pytest.raises(RuntimeError, match="path"):
        winter(tmp_path, "local", restart=True).check_root("one", TARGET)


def test_legacy_basic_hold_remains_releasable_without_check_evidence(repo: Path, tmp_path: Path) -> None:
    provider = BasicWorkspaceProvider(
        str(tmp_path), repos=[WorkspaceRepo("local", ORIGIN)], git=env_git(), inspection=inspection()
    )
    (repo.parent / ".blizzard-basic-env").write_text("one")
    (repo.parent / ".blizzard-active").touch()
    manifests = tmp_path / ".blizzard-manifests"
    manifests.mkdir()
    (manifests / "one.json").write_text(json.dumps([{"name": "local", "url": ORIGIN}]))
    assert provider.repos("one")[0].origin_url == ORIGIN
    with pytest.raises(RuntimeError, match="missing"):
        provider.check_root("one", TARGET)
    provider.release("one")
    with pytest.raises(RuntimeError, match="held"):
        provider.check_root("one", None)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("workspace", [False, True])
def test_replacement_before_first_check(repo: Path, tmp_path: Path, restart: bool, workspace: bool) -> None:
    provider = winter(tmp_path, "local")
    (repo.parent if workspace else repo).rename(tmp_path / "old")
    init(repo)
    if restart:
        provider = winter(tmp_path, "local", restart=True)
    with pytest.raises(RuntimeError, match="replaced"):
        provider.check_root("one", TARGET)
    with pytest.raises(RuntimeError, match="replaced"):
        provider.check_root("one", None)
    provider.acquire("next", 1, [])
    assert winter(tmp_path, "local", restart=True).check_root("one", TARGET) == repo


def test_lazy_environment_cannot_inherit_an_earlier_acquisition(tmp_path: Path) -> None:
    root = tmp_path / "one"
    root.mkdir()
    provider = winter(tmp_path)
    root.rename(tmp_path / "old")
    provider.acquire("next", 1, [])
    (tmp_path / "old").rename(root)
    with pytest.raises(RuntimeError, match="missing"):
        winter(tmp_path, restart=True).check_root("one", None)


def test_history_is_directional_even_for_identical_trees(repo: Path, tmp_path: Path) -> None:
    provider = winter(tmp_path, "local")
    assert not provider.changed("one", TARGET)
    git(repo, "commit", "--allow-empty", "-m", "ahead")
    assert provider.changed("one", TARGET)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "--detach", "HEAD^")
    assert not provider.changed("one", TARGET)
    git(repo, "commit", "--allow-empty", "-m", "diverged")
    assert provider.changed("one", TARGET)


@pytest.mark.parametrize("kind", ["staged", "unstaged", "rename", "deleted", "untracked", "ignored"])
def test_status(repo: Path, tmp_path: Path, kind: str) -> None:
    if kind in {"staged", "unstaged"}:
        (repo / "file").write_text("two")
        if kind == "staged":
            git(repo, "add", "file")
    elif kind == "rename":
        git(repo, "mv", "file", "new")
    elif kind == "deleted":
        (repo / "file").unlink()
    else:
        (repo / kind).touch()
    assert winter(tmp_path, "local").changed("one", TARGET) == (kind != "ignored")


def test_missing_or_shallow_base(repo: Path, tmp_path: Path) -> None:
    provider = winter(tmp_path, "local")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(RuntimeError, match="rev-parse"):
        provider.changed("one", TARGET)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / ".git" / "shallow").write_text(git(repo, "rev-parse", "HEAD") + "\n")
    with pytest.raises(RuntimeError, match="shallow"):
        provider.changed("one", TARGET)


def test_status_warning_is_not_clean(repo: Path, tmp_path: Path) -> None:
    tool = tmp_path / "git"
    tool.write_text(
        '#!/bin/sh\nfor arg do if [ "$arg" = status ]; then echo warning >&2; exit 0; fi; done\nexec /usr/bin/git "$@"\n'
    )
    tool.chmod(0o755)
    # Only the injected workspace profile sees the warning-producing Git.
    launch = WorkspaceLaunch(CHILDREN, tool_env().adding({"PATH": f"{tmp_path}:{os.environ['PATH']}"}))
    with pytest.raises(RuntimeError, match="status"):
        winter(tmp_path, "local", inspection=check_inspection(launch)).changed("one", TARGET)


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory permissions")
def test_unreadable_subtree(repo: Path, tmp_path: Path) -> None:
    subtree = repo / "locked"
    subtree.mkdir()
    (subtree / "unknown").touch()
    subtree.chmod(0)
    try:
        with pytest.raises(RuntimeError, match="status"):
            winter(tmp_path, "local").changed("one", TARGET)
    finally:
        subtree.chmod(0o700)
