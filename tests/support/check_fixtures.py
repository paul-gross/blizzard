"""A local check worktree with a configured forge identity; these tests never fetch."""

from pathlib import Path

from tests.support.child_launch import env_git
from tests.support.child_launch import inspection as local_inspection
from tests.support.winter_provider_fakes import FakeGit, FakeWinter
from winter_fleet.runner.environments.checks import CheckTarget, ICheckInspection
from winter_fleet.runner.environments.internal.winter_provider import WinterWorkspaceProvider
from winter_fleet.runner.environments.provider import WorktreeTarget

ORIGIN = "git@FORGE.example:prefix/org/repo.git"
TARGET = CheckTarget(
    WorktreeTarget("id", "slug", "org", "repo", "main", True),
    ("ssh://forge.example:22/prefix/org/repo", "https://forge.example/prefix/org/repo.git"),
)


def git(repo: Path, *args: str) -> str:
    return env_git().capture(repo, "-c", "user.name=Tester", "-c", "user.email=t@example.org", *args).strip()


def init(repo: Path, url: str = ORIGIN) -> None:
    repo.mkdir(parents=True)
    git(repo, "init", "-b", "main")
    git(repo, "remote", "add", "origin", url)
    (repo / "file").write_text("one")
    (repo / ".gitignore").write_text("ignored\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


class _PreparedGit(FakeGit):
    def origin_url(self, repo_workdir: Path) -> str:
        return env_git().origin_url(repo_workdir)


def winter(
    root: Path, *names: str, inspection: ICheckInspection | None = None, restart: bool = False
) -> WinterWorkspaceProvider:
    cli = FakeWinter()
    cli.worktrees = [
        {"kind": "worktree", "env": "one", "repo": name, "path": str(root / "one" / name)} for name in names
    ]
    provider = WinterWorkspaceProvider(
        str(root),
        env_pool=["one", "two"],
        spawn_root=str(root),
        winter=cli,
        git=_PreparedGit(),
        held_ids=lambda: ["one", "two"],
        inspection=inspection or local_inspection(),
    )
    if not restart:
        provider.acquire("chunk", 2, [])
    return provider
