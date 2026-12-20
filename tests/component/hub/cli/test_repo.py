"""``blizzard hub repo`` (component tier) — a real ``build_hosted_app`` the commands' requests
are routed into, headers included, so the recorded door is the CLI's own."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient

from tests.support.config_inputs import build_hosted_hub_app, init_hub
from tests.support.scaffolding import retire_credential
from tests.support.worker_http import Bound, bind_stubs, bind_transport
from winter_fleet.hub.cli import hub as hub_group

_HUB = "http://hub.local:8421"
_SENTINEL = "tok-planted-repo"
_COORDINATE = ["--forge", "forge-invalid", "--owner", "paul-gross", "--repo", "blizzard"]


_bound: dict[str, Bound] = {}
"""The collaborators the ``client`` fixture bound over its in-process app, for the invokers below."""


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = init_hub(tmp_path / "hub")
    with TestClient(build_hosted_hub_app(config)) as c:

        def forward(method: str, url: str, *, timeout: float, **kwargs: Any):
            return c.request(method.upper(), urlsplit(url).path, **kwargs)

        _bound["hub"] = bind_stubs(request=forward)
        yield c


def _cli(group: str, args: list[str], *, stdin: str | None = None):
    return _bound["hub"].runner.invoke(hub_group, [group, *args], input=stdin, env={"BZ_HUB_URL": _HUB})


def _repo(args: list[str]):
    return _cli("repo", args)


def _seed_forge() -> None:
    created = _cli("forge", ["create", "forge-invalid", "--kind", "github", "--api-base", "https://forge.invalid/api"])
    assert created.exit_code == 0, created.output


def _seed_credential() -> None:
    """The secret ``gh-test`` and the ``github.token`` credential ``gh`` on ``forge-invalid`` that reads it."""
    assert _cli("secret", ["create", "gh-test"], stdin=_SENTINEL).exit_code == 0
    created = _cli(
        "credential", ["create", "gh", "--forge", "forge-invalid", "--binding", "github.token", "--secret", "gh-test"]
    )
    assert created.exit_code == 0, created.output


def _seed() -> None:
    _seed_forge()
    _seed_credential()
    created = _repo(["create", "blizzard", *_COORDINATE, "--base-branch", "master", "--credential", "gh"])
    assert created.exit_code == 0, created.output
    assert "revision 1" in created.output


def test_create_list_and_show_with_and_without_json(client: TestClient) -> None:
    _seed()

    listed = json.loads(_repo(["list", "--json"]).stdout)
    assert listed == client.get("/api/repositories").json()["repositories"]
    assert [(r["slug"], r["name"]) for r in listed] == [("blizzard", "blizzard")]
    assert (
        f"blizzard  blizzard  {listed[0]['repository_id']}  r1  enabled  paul-gross/blizzard  master  history any"
        in _repo(["list"]).output
    )
    assert listed[0]["history"] == "any"
    assert _repo(["get", listed[0]["repository_id"]]).exit_code == 0
    shown = _repo(["get", "blizzard"])
    assert "revision 1" in shown.output
    assert "credential gh" in shown.output
    assert "history any" in shown.output
    shown_json = json.loads(_repo(["get", "blizzard", "--json"]).stdout)
    assert shown_json == client.get("/api/repositories/blizzard").json()
    assert shown_json["history"] == "any"
    assert _repo(["get", "nope"]).exit_code != 0


@pytest.mark.parametrize("history", ["linear", "single-commit"])
def test_list_shows_configured_history_in_text_and_json(client: TestClient, history: str) -> None:
    _seed()
    edited = _repo(["edit", "blizzard", "--history", history])
    assert edited.exit_code == 0, edited.output

    listed = json.loads(_repo(["list", "--json"]).stdout)
    assert listed == client.get("/api/repositories").json()["repositories"]
    assert listed[0]["history"] == history
    assert (
        f"blizzard  blizzard  {listed[0]['repository_id']}  r2  enabled  paul-gross/blizzard  master  history {history}"
        in _repo(["list"]).output
    )
    assert f"history {history}" in _repo(["get", "blizzard"]).output
    shown_json = json.loads(_repo(["get", "blizzard", "--json"]).stdout)
    assert shown_json == client.get("/api/repositories/blizzard").json()
    assert shown_json["history"] == history


def test_named_checks_inherit_override_and_restore(client: TestClient) -> None:
    _seed()
    assert _cli("project", ["create", "example"]).exit_code == 0
    assert _cli("project", ["link", "example", "--repository", "blizzard"]).exit_code == 0
    path = "/api/repositories/blizzard/checks"
    link = "/api/projects/example/repository-links/blizzard/checks"
    target = ["example", "test", "--repo", "blizzard"]
    created = _repo(["check", "add", "blizzard", "test", "--command", "uv run pytest", "--policy", "changed", "--json"])
    assert created.exit_code == 0, created.output
    assert json.loads(created.stdout) == client.get(path).json()
    assert "test  changed  repository  uv run pytest" in _repo(["check", "list", "blizzard"]).output
    assert _repo(["check", "add", "blizzard", "test", "--command", "false"]).exit_code != 0
    inherited = _cli("project", ["check", "get", *target, "--json"])
    assert json.loads(inherited.stdout) == client.get(link).json()["effective"][0]
    assert _cli("project", ["check", "edit", *target, "--command", "true"]).exit_code != 0
    assert _cli("project", ["check", "add", *target, "--command", "custom"]).exit_code == 0
    assert "link (override)" in _cli("project", ["check", "get", *target]).output
    edited = _repo(["check", "edit", "blizzard", "test", "--command", "new", "--if-match", "1", "--json"])
    assert json.loads(edited.stdout)["local"] == [{"slug": "test", "command": "new", "policy": "changed"}]
    stale = _repo(["check", "remove", "blizzard", "test", "--if-match", "1"])
    assert stale.exit_code != 0 and "Reload" in stale.output
    removed = _cli("project", ["check", "remove", *target, "--json"])
    assert json.loads(removed.stdout) == client.get(link).json()
    assert "test  changed  repository  new" in _cli("project", ["check", "get", *target]).output
    assert _repo(["check", "remove", "blizzard", "test"]).exit_code == 0
    assert _repo(["check", "get", "blizzard", "test"]).exit_code != 0


def test_check_get_and_edit_preserve_newer_hub_values() -> None:
    local = {"slug": "test", "command": "old", "policy": "future-policy"}
    effective = {**local, "source": "repository", "overrides": False, "new_field": "kept"}
    writes: list[dict[str, str]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.method == "PUT":
            writes.append(json.loads(request.content))
        return httpx2.Response(200, json={"revision": 1, "local": [local], "effective": [effective]})

    runner = bind_transport(respond).runner
    got = runner.invoke(hub_group, ["repo", "check", "get", "backend", "test", "--json"], env={"BZ_HUB_URL": _HUB})
    assert json.loads(got.stdout) == effective
    edited = runner.invoke(
        hub_group, ["repo", "check", "edit", "backend", "test", "--command", "new"], env={"BZ_HUB_URL": _HUB}
    )
    assert edited.exit_code == 0, edited.output
    assert writes == [{**local, "command": "new"}]


def test_workspace_check_collection_and_partial_edits(client: TestClient) -> None:
    assert _cli("project", ["create", "example"]).exit_code == 0
    add = ["check", "add", "example", "lint", "--command", "echo hello\nexit 0"]
    assert _cli("project", [*add, "--policy", "changed"]).exit_code != 0
    assert _cli("project", [*add, "--if-match", "0"]).exit_code == 0
    edited = _cli("project", ["check", "edit", "example", "lint", "--policy", "always", "--json"])
    assert json.loads(edited.stdout)["local"][0]["command"] == "echo hello\nexit 0"
    listing = _cli("project", ["check", "list", "example", "--json"])
    assert json.loads(listing.stdout) == client.get("/api/projects/example/checks").json()
    assert _cli("project", ["check", "edit", "example", "lint"]).exit_code == 2
    assert _cli("project", ["check", "remove", "example", "lint"]).exit_code == 0
    assert "no checks defined" in _cli("project", ["check", "list", "example"]).output


def test_forge_cli_create_edit_show_and_lifecycle(client: TestClient) -> None:
    created = _cli("forge", ["create", "ghe", "--kind", "github", "--api-base", "https://ghe.example/api/v3"])
    assert created.exit_code == 0, created.output
    listed = json.loads(_cli("forge", ["list", "--json"]).stdout)
    assert listed == client.get("/api/forges").json()["forges"]
    assert [(r["slug"], r["web_origin"]) for r in listed] == [("ghe", "https://ghe.example")]
    assert json.loads(_cli("forge", ["get", "ghe", "--json"]).stdout) == client.get("/api/forges/ghe").json()
    assert "revision 2" in _cli("forge", ["edit", "ghe", "--name", "Enterprise", "--if-match", "1"]).output
    assert _cli("forge", ["edit", "ghe", "--name", "Enterprise", "--if-match", "1"]).exit_code != 0
    assert "retired" in _cli("forge", ["retire", "ghe"]).output
    assert json.loads(_cli("forge", ["list", "--json"]).stdout) == []
    assert "enabled" in _cli("forge", ["enable", "ghe"]).output


def test_create_refuses_a_taken_coordinate_and_an_unknown_credential(client: TestClient) -> None:
    _seed()

    clash = _repo(["create", "other", *_COORDINATE, "--base-branch", "master", "--credential", "gh"])
    assert clash.exit_code != 0
    assert "repository blizzard" in clash.output
    missing = _repo(
        ["create", "other", *_COORDINATE[:-1], "other", "--base-branch", "master", "--credential", "missing"]
    )
    assert missing.exit_code != 0
    assert "credential" in missing.output


def test_edit_moves_the_revision_and_refuses_a_stale_if_match(client: TestClient) -> None:
    _seed()

    assert "revision 2" in _repo(["edit", "blizzard", "--base-branch", "main", "--if-match", "1"]).output
    stale = _repo(["edit", "blizzard", "--base-branch", "main", "--if-match", "1"])
    assert stale.exit_code != 0
    assert "revision 2" in stale.output
    assert _repo(["edit", "blizzard"]).exit_code != 0


def test_retire_enable_and_the_change_log(client: TestClient) -> None:
    _seed()
    _repo(["edit", "blizzard", "--base-branch", "main"])

    assert "retired" in _repo(["retire", "blizzard"]).output
    assert "blizzard" not in _repo(["list"]).output
    assert "blizzard" in _repo(["list", "--include-retired"]).output
    retire_credential(client, "gh")
    assert _cli("secret", ["retire", "gh-test"]).exit_code == 0
    refused = _repo(["enable", "blizzard"])
    assert refused.exit_code != 0
    assert "credential gh is retired" in refused.output

    raw = json.loads(_cli("config", ["changes", "--json", "--kind", "repository", "--all"]).stdout)["changes"]
    assert [(c["op"], c["door"]) for c in raw] == [("retire", "cli"), ("edit", "cli"), ("create", "cli")]
    assert raw[1]["diff"] == [
        {"field": "base_branch", "old": "master", "new": "main", "old_label": None, "new_label": None}
    ]
    text = _cli("config", ["changes", "--kind", "repository"]).output
    assert "cli  repository blizzard  r1  create" in text
    assert _SENTINEL not in text + json.dumps(raw)


def test_create_names_its_forge_by_forge_and_the_hub_refuses_one_naming_none(client: TestClient) -> None:
    _seed_forge()
    _seed_credential()
    named = ["--owner", "paul-gross", "--repo", "other", "--base-branch", "master", "--credential", "gh"]
    by_forge = _repo(["create", "other", "--forge", "forge-invalid", *named])
    assert by_forge.exit_code == 0, by_forge.output
    assert client.get("/api/repositories/other").json()["forge_slug"] == "forge-invalid"
    assert "forge forge-invalid" in _repo(["get", "other"]).output

    neither = _repo(["create", "third", *named])
    assert neither.exit_code == 1
    assert "forge" in neither.output
    assert client.get("/api/repositories/third").status_code == 404
    old = _repo(["create", "third", "--forge-api-url", "https://forge.invalid/api", *named])
    assert old.exit_code == 2
    assert "No such option" in old.output


def test_show_prints_the_policy_and_a_forge_its_capabilities(client: TestClient) -> None:
    _seed()

    shown = _repo(["show", "blizzard"])
    forge = json.loads(_repo(["show", "blizzard", "--json"]).stdout)["forge_slug"]
    offers = _cli("forge", ["show", forge])

    assert "policy merge-on-checks" in shown.output
    assert offers.exit_code == 0, offers.output
    assert "offers " in offers.output
    assert "checks.read" in offers.output


@pytest.mark.parametrize(
    ("args", "said"),
    [
        (["--policy", "merge-queue"], "landing_policy"),
        (["--park-timeout", "5"], "park_timeout_hours"),
        (["--park-timeout", "5", "--clear", "park-timeout"], "--park-timeout and --clear park-timeout contradict"),
        (["--no-ci-grace", "0"], "no_ci_grace_seconds"),
        (["--no-ci-grace", "5", "--clear", "no-ci-grace"], "--no-ci-grace and --clear no-ci-grace contradict"),
    ],
)
def test_edit_refuses_an_unknown_policy_a_timeout_off_park_and_a_value_beside_its_clear(
    client: TestClient, args: list[str], said: str
) -> None:
    _seed()

    refused = _repo(["edit", "blizzard", *args])

    assert refused.exit_code != 0
    assert said in refused.output
    assert client.get("/api/repositories/blizzard").json()["revision"] == 1


def test_create_takes_a_policy_and_clearing_the_timeout_on_edit_is_accepted(client: TestClient) -> None:
    _seed_forge()
    _seed_credential()
    created = _repo(
        [
            "create",
            "blizzard",
            *_COORDINATE,
            "--base-branch",
            "master",
            "--credential",
            "gh",
            "--policy",
            "merge-on-checks",
        ]
    )

    cleared = _repo(["edit", "blizzard", "--clear", "park-timeout"])

    assert created.exit_code == 0, created.output
    assert cleared.exit_code == 0, cleared.output
    assert "revision 1" in cleared.output


def test_allow_no_ci_flags_are_sparse_and_reversible(client: TestClient) -> None:
    _seed()
    assert client.get("/api/repositories/blizzard").json()["allow_no_ci"] is False
    enabled = _repo(["edit", "blizzard", "--allow-no-ci"])
    assert enabled.exit_code == 0, enabled.output
    assert client.get("/api/repositories/blizzard").json()["allow_no_ci"] is True
    assert _repo(["edit", "blizzard", "--name", "New name"]).exit_code == 0
    assert client.get("/api/repositories/blizzard").json()["allow_no_ci"] is True
    disabled = _repo(["edit", "blizzard", "--no-allow-no-ci"])
    assert disabled.exit_code == 0, disabled.output
    assert client.get("/api/repositories/blizzard").json()["allow_no_ci"] is False


def test_the_no_ci_grace_is_set_on_create_and_edit_shown_by_get_and_cleared(client: TestClient) -> None:
    _seed_forge()
    _seed_credential()
    created = _repo(
        [
            "create",
            "blizzard",
            *_COORDINATE,
            "--base-branch",
            "master",
            "--credential",
            "gh",
            "--no-ci-grace",
            "30",
        ]
    )
    assert created.exit_code == 0, created.output
    assert client.get("/api/repositories/blizzard").json()["no_ci_grace_seconds"] == 30
    assert "no-CI grace 30s" in _repo(["get", "blizzard"]).output

    edited = _repo(["edit", "blizzard", "--no-ci-grace", "45"])
    assert edited.exit_code == 0, edited.output
    assert client.get("/api/repositories/blizzard").json()["no_ci_grace_seconds"] == 45

    cleared = _repo(["edit", "blizzard", "--clear", "no-ci-grace"])
    assert cleared.exit_code == 0, cleared.output
    assert client.get("/api/repositories/blizzard").json()["no_ci_grace_seconds"] is None
    assert "no-CI grace" not in _repo(["get", "blizzard"]).output
