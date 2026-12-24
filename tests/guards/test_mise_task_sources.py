"""``mise.toml`` builds both apps from the API the code serves, and lets a check skip only on sources that cover every
file it reads (``blizzard:unit-test-scoped``). The guard reads ``mise.toml`` and ``git ls-files``; it starts no Mise."""

from __future__ import annotations

import fnmatch
import itertools
import os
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
def test_skipping_task_stamps_only_a_pass(name: str) -> None:
    # Mise records the source list even on a failed run, so an auto output would let a deleted source skip a failure.
    task = _tasks()[name]
    stamp = f".task-passes/{name}"
    in_dir = stamp if "dir" not in task else f"../{stamp}"
    assert task["outputs"] in ([stamp], [f"{{{{config_root}}}}/{stamp}"])
    run = task["run"]
    assert run.startswith(f"rm -f {in_dir} && "), "a failed run must leave no stamp"
    assert run.endswith(f" && mkdir -p {in_dir.rsplit('/', 1)[0]} && touch {in_dir}"), "only a pass writes the stamp"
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


_RELATIVE_PATH = re.compile(r"""['"]((?:\.\./)+[^'"]+)['"]""")


def _files_outside_web_the_specs_read() -> list[str]:
    """Every tracked file a relative path in web/projects/ reaches outside web/, as an import or a read."""
    root = repo_root()
    web = PurePosixPath("web")
    reached: set[str] = set()
    for source in _tracked("web/projects/"):
        if not source.endswith((".ts", ".mts", ".js")):
            continue
        for relative in _RELATIVE_PATH.findall((root / source).read_text(encoding="utf-8")):
            target = PurePosixPath(os.path.normpath(PurePosixPath(source).parent / relative))
            if not target.is_relative_to(web) and not str(target).startswith(".."):
                reached.update(_tracked(str(target)))
    return sorted(reached)


@pytest.mark.parametrize("name", ["web-lint", "web-test"])
def test_web_sources_cover_files_outside_web_the_specs_read(name: str) -> None:
    files = _files_outside_web_the_specs_read()
    assert "contracts/sse/manifest.json" in files
    assert "contracts/config/hub.json" in files
    assert _uncovered(name, files) == []


def test_glob_translation_keeps_star_within_one_directory() -> None:
    assert _glob_regex("web/*.json").match("web/package.json")
    assert not _glob_regex("web/*.json").match("web/projects/hub/tsconfig.json")
    assert _glob_regex("src/**/*.py").match("src/a.py")
    assert _glob_regex("src/**/*.py").match("src/a/b/c.py")
