"""`scripts/transfer_inventory.py` — what a repository move must not change, and the clones it leaves behind."""

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.transfer_inventory import bindings, checkouts, compare, repository

_OLD, _NEW = "old-owner/app", "new-owner/fleet"
_MOVES = {_OLD: _NEW}


def _repository(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "id": 7,
        "visibility": "public",
        "permissions": ["admin", "push"],
        "refs": {"refs/heads/master": "aaa", "refs/tags/v1": "bbb", "refs/tags/v1^{}": "aaa"},
        "releases": {"v1": {"app.whl": "sha256:1"}},
        "issues": {"1": "101 open", "2": "102 closed"},
        "pull_heads": {"3": "ccc"},
    }


def _snapshot(slug: str) -> dict[str, Any]:
    return {
        "repositories": {slug: _repository(slug)},
        "bindings": {"ws_1": {"slug": "app", "forge_id": "f", "retired": False, "address": slug}},
    }


def test_a_faithful_move_reports_nothing() -> None:
    assert compare(_snapshot(_OLD), _snapshot(_NEW), _MOVES) == []


@pytest.mark.parametrize(
    ("path", "value", "problem"),
    [
        (("id",), 8, "id 7 became 8"),
        (("name",), "elsewhere/fleet", "answers as elsewhere/fleet, so this address is a redirect"),
        (("visibility",), "private", "visibility public became private"),
        (("permissions",), ["push"], "permission admin lost"),
        (("refs", "refs/heads/master"), "ddd", "refs refs/heads/master: expected aaa, found ddd"),
        (("refs", "refs/tags/v1^{}"), None, "refs refs/tags/v1^{}: missing"),
        (("releases", "v1"), {}, "releases v1: expected {'app.whl': 'sha256:1'}, found {}"),
        (("issues", "2"), None, "issues 2: missing"),
        (("issues", "1"), "901 open", "issues 1: expected 101 open, found 901 open"),
        (("pull_heads", "3"), "ddd", "pull_heads 3: expected ccc, found ddd"),
    ],
)
def test_each_lost_or_changed_fact_is_named(path: tuple[str, ...], value: Any, problem: str) -> None:
    after = _snapshot(_NEW)
    held = after["repositories"][_NEW]
    for key in path[:-1]:
        held = held[key]
    if value is None:
        del held[path[-1]]
    else:
        held[path[-1]] = value
    assert compare(_snapshot(_OLD), after, _MOVES) == [f"{_NEW}: {problem}"]


def test_an_unreadable_or_absent_repository_is_a_problem() -> None:
    after = _snapshot(_NEW)
    after["repositories"][_NEW] = {"error": "HTTP 404"}
    assert compare(_snapshot(_OLD), after, _MOVES) == [f"{_NEW}: unreadable: HTTP 404"]
    after["repositories"] = {}
    assert compare(_snapshot(_OLD), after, _MOVES) == [f"{_NEW}: not in the later snapshot"]


def test_a_later_snapshot_of_the_old_address_is_called_a_redirect() -> None:
    after = _snapshot(_NEW)
    after["repositories"][_OLD] = after["repositories"].pop(_NEW)
    assert compare(_snapshot(_OLD), after, _MOVES) == [
        f"{_NEW}: not in the later snapshot: it read {_OLD}, which is a redirect"
    ]


def test_a_binding_left_behind_or_created_afresh_is_a_problem() -> None:
    after = _snapshot(_NEW)
    left = copy.deepcopy(after)
    left["bindings"]["ws_1"]["address"] = _OLD
    assert len(compare(_snapshot(_OLD), left, _MOVES)) == 1
    after["bindings"]["ws_2"] = after["bindings"].pop("ws_1")
    assert compare(_snapshot(_OLD), after, _MOVES) == ["binding ws_1: missing", "binding ws_2: not there before"]


def test_a_repository_is_read_with_read_only_calls_and_a_refusal_is_recorded() -> None:
    calls: list[list[str]] = []

    def answer(command: list[str]) -> str:
        calls.append(command)
        if command[0] == "git":
            return "aaa\trefs/heads/master\n"
        path = command[-1]
        if path == f"repos/{_OLD}":
            return json.dumps({"full_name": _NEW, "id": 7, "visibility": "public", "permissions": {"push": True}})
        if "/releases" in path:
            return json.dumps([[{"tag_name": "v1", "assets": [{"name": "a", "digest": "sha256:1"}]}], []])
        if "/issues" in path:
            return json.dumps(
                [[{"number": 1, "id": 101, "state": "open"}], [{"number": 2, "id": 102, "state": "open"}]]
            )
        return json.dumps([[{"number": 2, "head": {"sha": "ccc"}}]])

    read = repository(_OLD, answer)
    assert (read["name"], read["issues"], read["pull_heads"]) == (
        _NEW,
        {"1": "101 open", "2": "102 open"},
        {"2": "ccc"},
    )
    assert read["releases"] == {"v1": {"a": "sha256:1"}}
    assert all(call[:2] in (["gh", "api"], ["git", "ls-remote"]) for call in calls)
    assert not any(flag in call for call in calls for flag in ("-X", "--method", "-f", "-F", "--input"))

    def refuse(command: list[str]) -> str:
        raise subprocess.CalledProcessError(1, command, stderr="HTTP 404\n")

    assert repository(_OLD, refuse) == {"error": "HTTP 404"}


def test_bindings_keep_ids_and_addresses_and_drop_the_rest(tmp_path: Path) -> None:
    common = {"slug": "app", "forge_id": "f", "retired": False, "credential_slug": "secret-name"}
    sources, repositories = tmp_path / "sources.json", tmp_path / "repositories.json"
    built_in = common | {"work_source_id": None, "locator": None}
    sources.write_text(json.dumps([built_in, common | {"work_source_id": "ws_1", "locator": _OLD}]))
    repositories.write_text(json.dumps([common | {"repository_id": "rp_1", "owner": "old-owner", "repo": "app"}]))
    kept = {"slug": "app", "forge_id": "f", "retired": False, "address": _OLD}
    assert bindings(sources, repositories) == {"ws_1": kept, "rp_1": kept}


def test_checkouts_name_each_clone_once_and_change_nothing(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], check=True, capture_output=True)

    remotes = {
        "stale": f"git@github.com:{_OLD}.git",
        "alias": f"git@work-github:{_OLD}.git",
        "moved": f"git@github.com:{_NEW}.git",
        "other": "https://github.com/old-owner/app-extras",
    }
    for name, url in remotes.items():
        git("init", "-q", str(tmp_path / "projects" / name))
        git("-C", str(tmp_path / "projects" / name), "remote", "add", "origin", url)
    stale = tmp_path / "projects" / "stale"
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.test")
    git("-C", str(stale), *identity, "commit", "-q", "--allow-empty", "-m", "one")
    git("-C", str(stale), "worktree", "add", "-q", str(tmp_path / "env" / "stale"))
    config = (stale / ".git" / "config").read_bytes()

    first = checkouts([tmp_path], _MOVES)
    assert len(first) == 4  # fetch and push for each of the two clones
    assert [line for line in first if "work-github" in line and "custom host" in line]
    assert not any("moved" in line or "other" in line for line in first)
    assert checkouts([tmp_path], _MOVES) == first
    assert (stale / ".git" / "config").read_bytes() == config
