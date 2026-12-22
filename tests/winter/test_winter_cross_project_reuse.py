"""One pool environment reused across two projects of one repository that start from different branches, under the
real ``winter`` CLI.

Each project's chunk names the repository's target: the overriding project's ``rust-rewrite``, the inheriting
project's ``main``. A released environment the other project's chunk reacquires starts on that chunk's target, never
on the previous tenant's. Local-only — see ``tests/winter/support.py`` for the gate."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.winter.support import WinterBinding, each_binding, winter_binding_gate
from winter_fleet.runner.environments.provider import WorktreeTarget

pytestmark = [pytest.mark.winter_binding, winter_binding_gate]

_OWNER, _REPO = "acme", "toy"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def _origin_with_two_branches(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A bare origin under an owner directory, holding ``main`` and a ``rust-rewrite`` one commit ahead of it."""
    origin = tmp_path / "origins" / _OWNER / f"{_REPO}.git"
    origin.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "t@t")
    _git(seed, "config", "user.name", "t")
    (seed / "README.md").write_text("# toy\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "seed")
    _git(seed, "switch", "-c", "rust-rewrite")
    (seed / "RUST.md").write_text("rewritten\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "rewrite")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "origin", "main", "rust-rewrite")
    heads = {branch: _git(seed, "rev-parse", branch) for branch in ("main", "rust-rewrite")}
    return origin, heads


def _config(origin: Path) -> str:
    """The ``.winter/config.toml`` over ``origin``, addressed by a ``file://localhost`` URL so the worktree's origin
    names the repository's owner, as a forge origin does."""
    return f'main_branch = "main"\n\n[[project_repository]]\nname = "{_REPO}"\nurl = "file://localhost{origin}"\n'


def _target(branch: str, *, inherited: bool) -> WorktreeTarget:
    return WorktreeTarget(
        repository_id="repo_toy",
        repository_slug=_REPO,
        owner=_OWNER,
        repo=_REPO,
        base_branch=branch,
        inherited=inherited,
    )


@each_binding
def test_a_released_env_reacquired_by_the_other_projects_chunk_starts_on_that_chunks_target(
    binding: WinterBinding, tmp_path: Path
) -> None:
    origin, heads = _origin_with_two_branches(tmp_path)
    provider = binding.over(binding.workspace(tmp_path, _config(origin)), ["e1"])
    overriding, inheriting = _target("rust-rewrite", inherited=False), _target("main", inherited=True)

    landed: list[tuple[str, str]] = []
    for chunk, target in (("ch_override", overriding), ("ch_inherit", inheriting), ("ch_override_again", overriding)):
        [acquired] = provider.acquire(chunk, 1, held_ids=[], targets=[target])
        repo = Path(acquired.workdir) / _REPO
        landed.append((acquired.environment_id, _git(repo, "rev-parse", "HEAD")))
        assert _git(repo, "status", "--porcelain") == ""
        (repo / "LEFT-BEHIND.md").write_text("the previous tenant's dirt\n")
        provider.release(acquired.environment_id)

    assert landed == [("e1", heads["rust-rewrite"]), ("e1", heads["main"]), ("e1", heads["rust-rewrite"])]
