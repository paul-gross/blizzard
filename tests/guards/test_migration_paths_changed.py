"""``scripts/migration-paths-changed.sh`` — which diffs call for the two-backend migration proof, and that its path
list still holds the support modules the migration trees and fixtures import directly, and that fixture tests outside the trees trigger it."""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts" / "migration-paths-changed.sh"
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.test",
}
_TREES = tuple(f"src/winter_fleet/{store}/store/migrations/tests" for store in ("hub", "runner"))
_PACKAGE = "tests/support/migrations"
#: The fixtures that select a backend, so a test taking one runs under the proof's second pass.
_FIXTURES = {"store_backend", "store_selection", "migrated_hub", "runner_host"}


def _listed() -> list[str]:
    block = re.search(r"^paths=\(\n(.*?)^\)$", _SCRIPT.read_text(), re.MULTILINE | re.DOTALL)
    assert block is not None
    return [line.strip() for line in block[1].splitlines() if line.strip() and not line.strip().startswith("#")]


def _covered(path: str) -> bool:
    return any(path == entry or path.startswith(f"{entry}/") for entry in _listed())


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env={**os.environ, **_GIT_ENV})


def _commit(repo: Path, path: str) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"{file.read_text() if file.exists() else ''}change\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


@pytest.fixture
def pull_request(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "master")
    _commit(tmp_path, "src/winter_fleet/hub/store/schema.py")
    _git(tmp_path, "tag", "base")
    _git(tmp_path, "switch", "-q", "-c", "head")
    return tmp_path


def _changed(repo: Path, base: str = "base") -> str:
    result = subprocess.run([str(_SCRIPT), base, "HEAD"], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


@pytest.mark.parametrize(
    "path",
    [
        "src/winter_fleet/hub/store/migrations/versions/20990101_0000_new.py",
        "src/winter_fleet/runner/store/migrations/env.py",
        "src/winter_fleet/runner/store/migrations/tests/20990101_0000_new_test.py",
        "src/winter_fleet/hub/store/schema.py",
        "src/winter_fleet/runner/store/schema.py",
        "src/winter_fleet/foundation/store/migrations.py",
        "src/winter_fleet/foundation/store/utc.py",
        "src/winter_fleet/foundation/store/engine.py",
        "src/winter_fleet/hub/store/__init__.py",
        "src/winter_fleet/runner/store/__init__.py",
        "tests/support/migrations/census.py",
        "tests/support/scaffolding.py",
        "tests/support/revision_age.py",
        ".github/workflows/pr.yml",
        ".github/workflows/migration-backends.yml",
        "scripts/postgres-migration-fixtures.sh",
    ],
)
def test_a_diff_touching_a_listed_path_is_relevant(pull_request: Path, path: str) -> None:
    _commit(pull_request, path)
    assert _changed(pull_request) == "true"


def test_a_diff_touching_only_other_paths_is_not(pull_request: Path) -> None:
    for path in ("README.md", "pyproject.toml", "src/winter_fleet/hub/runtime.py", "tests/support/repo_files.py"):
        _commit(pull_request, path)
    assert _changed(pull_request) == "false"


def test_a_change_the_base_gained_since_the_branch_left_it_is_not_the_pull_requests(pull_request: Path) -> None:
    _commit(pull_request, "README.md")
    _git(pull_request, "switch", "-q", "master")
    _commit(pull_request, "src/winter_fleet/hub/store/schema.py")
    _git(pull_request, "switch", "-q", "head")
    assert _changed(pull_request, "master") == "false"


def test_a_revision_the_history_lacks_fails_rather_than_answering(pull_request: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        _changed(pull_request, "no-such-revision")


def test_every_listed_path_exists() -> None:
    assert [entry for entry in _listed() if not (repo_root() / entry).exists()] == []


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


def _support_imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.update({node.module, *(f"{node.module}.{alias.name}" for alias in node.names)})
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    files = (f"{name.replace('.', '/')}.py" for name in names if name.startswith("tests.support."))
    return {file for file in files if (repo_root() / file).is_file()}


def test_every_support_module_the_trees_and_the_fixtures_import_is_listed() -> None:
    sources = [path for root in (*_TREES, _PACKAGE) for path in (repo_root() / root).rglob("*.py")]
    imported = {module for source in sources for module in _support_imports(source)}
    assert imported  # the scan sees the imports at all
    assert sorted(module for module in imported if not _covered(module)) == []


@pytest.mark.parametrize("fixture", sorted(_FIXTURES))
@pytest.mark.parametrize(
    "path",
    [
        "tests/component/test_new.py",
        "tests/component/novel_backend_test.py",
        "exemplars/python/tests/component/test_novel_backend.py",
        "exemplars/python/exemplar/hub/store/migrations/tests/novel_backend_test.py",
    ],
)
def test_an_unlisted_fixture_test_triggers_on_add_edit_and_removal(pull_request: Path, fixture: str, path: str) -> None:
    file = pull_request / path
    file.parent.mkdir(parents=True)
    file.write_text(f"def test_new({fixture}):\n    pass\n")
    _git(pull_request, "add", path)
    _git(pull_request, "commit", "-m", "add")
    assert _changed(pull_request) == "true"
    _commit(pull_request, path)
    assert _changed(pull_request, "HEAD^") == "true"
    file.unlink()
    _git(pull_request, "commit", "-am", "remove")
    assert _changed(pull_request, "HEAD^") == "true"


def test_an_unrelated_test_does_not_trigger_the_proof(pull_request: Path) -> None:
    _commit(pull_request, "tests/test_other.py")
    assert _changed(pull_request) == "false"


def test_a_new_test_inherits_a_backend_fixture_from_an_unchanged_parent(pull_request: Path) -> None:
    (pull_request / "tests/component").mkdir(parents=True)
    (pull_request / "tests/conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef backend_variant(store_backend):\n    return store_backend\n"
    )
    _git(pull_request, "add", "tests/conftest.py")
    _git(pull_request, "commit", "-m", "shared fixture")
    (pull_request / "tests/component/test_new_variant.py").write_text(
        "def test_variant(backend_variant):\n    assert backend_variant\n"
    )
    _git(pull_request, "add", "tests/component/test_new_variant.py")
    _git(pull_request, "commit", "-m", "new consumer")
    assert _changed(pull_request, "HEAD^") == "true"
