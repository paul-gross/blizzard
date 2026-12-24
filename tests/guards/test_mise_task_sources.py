"""``mise.toml`` builds both apps from the API the code serves, and lets a check skip only on sources that cover every
file it reads (``blizzard:unit-test-scoped``). The guard reads ``mise.toml`` and ``git ls-files``; it starts no Mise."""

from __future__ import annotations

import fnmatch
import itertools
import re
import subprocess
import tomllib
from pathlib import PurePosixPath
from typing import Any, cast

import pytest

from tests.support.repo_files import repo_root

#: ``web-build`` reaches ``export-openapi`` through the client generation.
_CHAIN = ("web-build", "web-generate-client", "export-openapi")

#: The web/ settings files a web check reads: Angular, TypeScript, ESLint, Vitest and npm's lockfile.
_WEB_SETTINGS = ("web/*.js", "web/*.ts", "web/*.mts", "web/*.json")


def _tasks() -> dict[str, dict[str, Any]]:
    with (repo_root() / "mise.toml").open("rb") as handle:
        return cast("dict[str, dict[str, Any]]", tomllib.load(handle)["tasks"])


def _tracked(*pathspecs: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", *pathspecs], cwd=repo_root(), capture_output=True, check=True, text=True
    )
    return [path for path in result.stdout.split("\0") if path]


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate a Mise source glob: ``**/`` spans directories, ``*`` stays within one."""
    out = ""
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out, index = out + "(?:.*/)?", index + 3
        elif pattern.startswith("**", index):
            out, index = out + ".*", index + 2
        elif pattern[index] == "*":
            out, index = out + "[^/]*", index + 1
        else:
            out, index = out + re.escape(pattern[index]), index + 1
    return re.compile(out + r"\Z")


def _sources(name: str) -> list[re.Pattern[str]]:
    """A task's sources as repo-relative patterns, resolved against its ``dir`` as Mise resolves them."""
    task = _tasks()[name]
    base = PurePosixPath(task.get("dir", "."))
    patterns: list[re.Pattern[str]] = []
    for source in task["sources"]:
        prefix = "{{config_root}}/"
        relative = source.removeprefix(prefix) if source.startswith(prefix) else str(base / source)
        patterns.append(_glob_regex(relative.removeprefix("./")))
    return patterns


def _uncovered(name: str, paths: list[str]) -> list[str]:
    patterns = _sources(name)
    return [path for path in paths if not any(pattern.match(path) for pattern in patterns)]


def test_web_build_reaches_export_openapi() -> None:
    tasks = _tasks()
    for task, dependency in itertools.pairwise(_CHAIN):
        assert dependency in tasks[task].get("depends", []), f"{task} must depend on {dependency}"


@pytest.mark.parametrize("name", _CHAIN)
def test_chain_task_runs_every_time(name: str) -> None:
    # Mise compares file times, so a wrong committed API document would look current to a sourced task.
    assert "sources" not in _tasks()[name]


@pytest.mark.parametrize("name", ["typecheck", "web-lint", "web-test"])
def test_skipping_task_records_its_pass(name: str) -> None:
    task = _tasks()[name]
    assert task.get("outputs") == {"auto": True}
    assert any(pattern.match("mise.toml") for pattern in _sources(name))


def _pyright_files() -> list[str]:
    with (repo_root() / "pyproject.toml").open("rb") as handle:
        settings = tomllib.load(handle)["tool"]["pyright"]
    assert settings["include"] == ["."], "the guard below assumes Pyright checks the whole tree"
    excludes = [pattern.removeprefix("**/") for pattern in settings["exclude"]]

    def excluded(path: str) -> bool:
        parts = PurePosixPath(path).parts
        prefixes = ["/".join(parts[:end]) for end in range(1, len(parts))]
        return any(
            fnmatch.fnmatchcase(part, pattern) for part in parts[:-1] for pattern in excludes if "/" not in pattern
        ) or any(prefix == pattern for prefix in prefixes for pattern in excludes)

    return [path for path in _tracked("*.py", "*.pyi") if not excluded(path)]


def test_typecheck_sources_cover_pyright_files() -> None:
    files = _pyright_files()
    assert files
    assert _uncovered("typecheck", files) == []
    assert _uncovered("typecheck", ["pyproject.toml", "uv.lock"]) == []


@pytest.mark.parametrize("name", ["web-lint", "web-test"])
def test_web_sources_cover_projects_and_settings(name: str) -> None:
    files = _tracked("web/projects/", *(f":(glob){pattern}" for pattern in _WEB_SETTINGS))
    assert "web/package-lock.json" in files
    assert _uncovered(name, files) == []


def test_web_test_sources_cover_sse_contracts() -> None:
    files = _tracked("contracts/sse/")
    assert files
    assert _uncovered("web-test", files) == []


def test_glob_translation_keeps_star_within_one_directory() -> None:
    assert _glob_regex("web/*.json").match("web/package.json")
    assert not _glob_regex("web/*.json").match("web/projects/hub/tsconfig.json")
    assert _glob_regex("src/**/*.py").match("src/a.py")
    assert _glob_regex("src/**/*.py").match("src/a/b/c.py")
