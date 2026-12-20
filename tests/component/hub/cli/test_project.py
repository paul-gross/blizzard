"""``blizzard hub project create|list|get|edit|link|unlink|order|position|base`` against a real hub: a project is named by its id, its
slug or a slug it left; its work-source and repository links are linked, shown and unlinked, each change carrying the
CLI's door; its repositories are shown, ordered and moved in its landing order, each with its base branch, which a link may name
for itself; a call that needs a project and names none, on a tenant holding several, prints the tenant's projects and
asks for ``--project``; ``--tenant`` names the tenant a project verb acts in; and ``--project`` is offered optional
on the command line, its help stating what it does."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
import httpx2
import pytest
from click.testing import CliRunner, Result
from fastapi.testclient import TestClient

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    ensure_fixture_credential,
    ensure_fixture_forge,
    seed_project,
)
from tests.support.worker_http import Bound, bind_stubs
from winter_fleet.hub.api.auth_session import TENANT_HEADER
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.domain.projects.order import LandingOrderConflict
from winter_fleet.hub.store.internal.project_position_store import ProjectPositionStore

_HUB_URL = "http://testserver"

Cli = Callable[..., Result]


def _ok(response: httpx2.Response, status: int = 201) -> None:
    assert response.status_code == status, response.text


def _seed_records(client: TestClient) -> None:
    """The work source ``acme`` and the repository ``acme-repo``, each acting with its forge's fixture credential."""
    forge = ensure_fixture_forge(client, "https://api.github.com")
    _ok(
        client.post(
            "/api/work-sources",
            json={
                "slug": "acme",
                "provider": "github",
                "locator": "a/w",
                "credential": ensure_fixture_credential(client, forge),
                "forge": forge,
            },
        )
    )
    repository = {
        "slug": "acme-repo",
        "forge": (forge := ensure_fixture_forge(client, "https://forge.example")),
        "owner": "acme",
        "repo": "widgets",
        "base_branch": "main",
        "credential": ensure_fixture_credential(client, forge),
    }
    _ok(client.post("/api/repositories", json=repository))


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, link=False)
    _seed_records(hub.client)
    return hub


_bound: dict[str, Bound] = {}
"""The collaborators the routing fixture bound over the in-process hub, for the invokers below."""


@pytest.fixture
def sent(hub: HubHarness) -> list[dict[str, str]]:
    """Route every call the CLI makes to ``hub``, and hand back the headers each one sent, in order."""
    headers_sent: list[dict[str, str]] = []

    def forward(method: str, url: str, *, timeout: float, headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
        headers_sent.append(dict(headers or {}))
        return hub.client.request(method, url, headers=headers, **kwargs)

    _bound["hub"] = bind_stubs(request=forward)
    return headers_sent


def _cli(*argv: str) -> Result:
    return _bound["hub"].runner.invoke(hub_group, ["project", *argv, "--hub-url", _HUB_URL])


def _said(result: Result) -> list[str]:
    """The CLI's own lines, without the hub's log lines that share the captured stream."""
    return [line for line in result.output.splitlines() if '"event": ' not in line]


def _json(result: Result) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(_said(result)[-1])


def _changes(hub: HubHarness, kind: str) -> list[dict[str, Any]]:
    resp = hub.client.get("/api/config/changes", params={"record_kind": kind})
    _ok(resp, 200)
    return resp.json()["changes"]


@pytest.mark.usefixtures("sent")
def test_create_names_the_project_by_its_slug_unless_given_a_name_and_list_and_show_read_it(hub: HubHarness) -> None:
    created = _cli("create", "widgets", "--description", "the widget line")
    named = _json(_cli("create", "gears", "--name", "Gear works", "--json"))

    assert created.exit_code == 0, created.output
    assert _said(created)[0].startswith("project widgets created at revision 1 — id ")
    widgets = _json(_cli("get", "widgets", "--json"))
    assert (widgets["slug"], widgets["name"], widgets["description"]) == ("widgets", "widgets", "the widget line")
    assert (named["slug"], named["name"]) == ("gears", "Gear works")
    listed = _said(_cli("list"))
    assert f"gears  Gear works  {named['color']}  {named['project_id']}  r1" in listed
    assert f"widgets  widgets  {widgets['color']}  {widgets['project_id']}  r1" in listed
    assert _json(_cli("list", "--json")) == hub.client.get("/api/projects").json()["projects"]
    assert {row["slug"] for row in _json(_cli("list", "--json"))} == {"default", "gears", "widgets"}
    by_id = _said(_cli("get", named["project_id"]))
    assert by_id[:4] == [
        "gears  Gear works  revision 1",
        f"id {named['project_id']}  created {named['created_at']}",
        f"color {named['color']}",
        "description -",
    ]
    assert [change["door"] for change in _changes(hub, "project") if change["record_key"] == named["project_id"]] == [
        "cli"
    ]


@pytest.mark.usefixtures("sent")
def test_create_and_show_refusals_name_what_was_refused() -> None:
    assert _cli("create", "widgets").exit_code == 0

    taken = _cli("create", "widgets")
    malformed = _cli("create", "Not A Slug")
    unknown = _cli("get", "nowhere")

    assert taken.exit_code != 0
    assert "widgets" in taken.output
    assert malformed.exit_code != 0
    assert "slug" in malformed.output
    assert unknown.exit_code != 0


@pytest.mark.usefixtures("sent")
def test_edit_changes_only_the_fields_given_and_the_slug_left_still_names_the_project() -> None:
    project_id = _json(_cli("create", "widgets", "--json"))["project_id"]

    edited = _cli("edit", "widgets", "--slug", "gadgets", "--name", "Gadgets")
    by_former_slug = _json(_cli("get", "widgets", "--json"))
    stale = _cli("edit", project_id, "--description", "late", "--if-match", "1")
    nothing = _cli("edit", "gadgets")

    assert edited.exit_code == 0, edited.output
    assert _said(edited) == ["project gadgets is at revision 2"]
    assert (by_former_slug["project_id"], by_former_slug["name"], by_former_slug["description"]) == (
        project_id,
        "Gadgets",
        "",
    )
    assert stale.exit_code != 0
    assert "revision" in stale.output
    assert nothing.exit_code != 0
    assert "nothing to change" in nothing.output


@pytest.mark.usefixtures("sent")
def test_link_and_unlink_a_work_source_and_a_repository_by_slug_and_by_id(hub: HubHarness) -> None:
    project_id = _json(_cli("create", "widgets", "--json"))["project_id"]

    source = _cli("link", "widgets", "--source", "acme")
    repository = _cli("link", project_id, "--repository", "acme-repo")
    shown = _said(_cli("get", "widgets"))
    unlinked_source = _cli("unlink", project_id, "--source", "acme")
    unlinked_repository = _json(_cli("unlink", "widgets", "--repository", "acme-repo", "--json"))
    after = _json(_cli("get", "widgets", "--json"))

    assert _said(source) == ["project widgets is linked to work source acme"]
    assert _said(repository) == [f"project {project_id} is linked to repository acme-repo"]
    assert shown[-3:] == [
        "sources acme, hub (built in)",
        "repositories, in landing order:",
        "  acme-repo  unranked  branch main (inherited)",
    ]
    assert _said(unlinked_source) == [f"project {project_id} is unlinked from work source acme"]
    assert (unlinked_repository["name"], unlinked_repository["linked"]) == ("acme-repo", False)
    assert [row["name"] for row in after["source_links"]] == ["hub"]
    assert after["repository_links"] == []
    # The build links what it seeds to the default project; only this project's link changes are the CLI's.
    link_changes = _changes(hub, "project_source_link") + _changes(hub, "project_repository_link")
    assert {(c["op"], c["door"]) for c in link_changes if c["project_id"] == project_id} == {
        ("create", "cli"),
        ("retire", "cli"),
    }


@pytest.mark.usefixtures("sent")
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("link", "widgets"), "exactly one of --source or --repository"),
        (("unlink", "widgets", "--source", "acme", "--repository", "acme-repo"), "exactly one of"),
        (("unlink", "widgets", "--source", "hub"), "built in"),
        (("unlink", "widgets", "--repository", "acme-repo"), "acme-repo"),
        (("link", "widgets", "--source", "nowhere"), "nowhere"),
        (("link", "nowhere", "--repository", "acme-repo"), "nowhere"),
    ],
)
def test_a_link_verb_refuses_a_target_it_cannot_link_or_unlink(argv: tuple[str, ...], said: str) -> None:
    assert _cli("create", "widgets").exit_code == 0

    result = _cli(*argv)

    assert result.exit_code != 0
    assert said in result.output


def test_a_call_needing_a_project_on_a_tenant_holding_several_prints_its_projects(
    hub: HubHarness, sent: list[dict[str, str]]
) -> None:
    only = default_project(hub.engine)
    second = seed_project(hub.engine, "gears")

    result = _bound["hub"].runner.invoke(hub_group, ["scope", "create", "billing", "--hub-url", _HUB_URL])

    assert result.exit_code != 0
    said = _said(result)
    assert "name the one to act in with --project <id|slug>" in said[0]
    assert {line.split()[0] for line in said[2:] if line.startswith("  ")} == {only, second}
    assert f"  {second}  gears  gears" in said


def test_tenant_names_the_tenant_a_project_verb_acts_in(hub: HubHarness, sent: list[dict[str, str]]) -> None:
    bravo = hub.add_tenant("bravo")

    created = _cli("create", "widgets", "--tenant", bravo.tenant)
    in_bravo = _json(_cli("list", "--json", "--tenant", bravo.tenant))

    assert created.exit_code == 0, created.output
    assert {row["slug"] for row in in_bravo} == {"default", "widgets"}
    assert [p.slug for p in hub.default_adapter(IReadProjectRepository).list_all()] == ["default"]
    assert sent and all(headers[TENANT_HEADER] == bravo.tenant for headers in sent)


@pytest.mark.parametrize(
    ("verb", "effect"),
    [
        ("create", "Create project SLUG at revision 1"),
        ("list", "List the tenant's projects"),
        ("get", "repositories linked to it, in landing order"),
        ("edit", "Change only the fields given on PROJECT"),
        ("link", "work ingested from that source can belong to"),
        ("unlink", "no longer goes to PROJECT"),
        ("order", "Set PROJECT's whole landing order"),
        ("position", "Move REPOSITORY in PROJECT's landing order"),
        ("base", "Set the branch PROJECT's chunks start from and land into"),
    ],
)
def test_each_project_verbs_help_states_its_effect(verb: str, effect: str) -> None:
    result = CliRunner().invoke(hub_group, ["project", verb, "--help"])

    assert result.exit_code == 0, result.output
    assert effect in " ".join(result.output.split())
    assert "/api/" not in result.output


@pytest.mark.parametrize(("required_by_hub", "says"), [(True, "Needed only when"), (False, "Show only this project")])
def test_project_option_is_optional_on_the_command_line_and_says_what_it_does(required_by_hub: bool, says: str) -> None:
    @click.command()
    @project_option(required_by_hub=required_by_hub)
    def verb(project: str | None) -> None:
        click.echo(json.dumps(project_query(project)))

    named = CliRunner().invoke(verb, ["--project", "gears"])
    unnamed = CliRunner().invoke(verb, [])
    shown = CliRunner().invoke(verb, ["--help"])

    assert json.loads(named.stdout) == {"project": "gears"}
    assert json.loads(unnamed.stdout) == {}
    assert says in " ".join(shown.output.split())


@pytest.mark.usefixtures("sent")
def test_color_is_stated_on_create_and_edit_and_the_hub_refuses_a_name_outside_the_palette() -> None:
    created = _json(_cli("create", "widgets", "--color", "teal", "--json"))
    edited = _json(_cli("edit", "widgets", "--color", "pink", "--json"))
    refused = _cli("edit", "widgets", "--color", "mauve")

    assert (created["color"], edited["color"], edited["revision"]) == ("teal", "pink", 2)
    assert refused.exit_code != 0
    assert "mauve" in refused.output


@pytest.mark.usefixtures("sent")
def test_a_hex_color_is_stated_on_create_and_edit_and_a_malformed_one_is_refused_naming_both_forms() -> None:
    created = _json(_cli("create", "widgets", "--color", "#14B8A6", "--json"))
    edited = _json(_cli("edit", "widgets", "--color", "#ff8800", "--json"))
    refused = _cli("edit", "widgets", "--color", "#abc")

    assert (created["color"], edited["color"], edited["revision"]) == ("#14b8a6", "#ff8800", 2)
    assert refused.exit_code != 0
    assert "#rrggbb" in refused.output and "teal" in refused.output


def _seed_second_repository(client: TestClient) -> None:
    repository = {
        "slug": "acme-lib",
        "forge": (forge := ensure_fixture_forge(client, "https://forge.example")),
        "owner": "acme",
        "repo": "lib",
        "base_branch": "main",
        "credential": ensure_fixture_credential(client, forge),
    }
    _ok(client.post("/api/repositories", json=repository))


@pytest.mark.usefixtures("sent")
def test_show_lists_the_repositories_unranked_by_slug_until_order_ranks_them(hub: HubHarness) -> None:
    _seed_second_repository(hub.client)
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-repo")
    _cli("link", "widgets", "--repository", "acme-lib")

    unranked = _said(_cli("show", "widgets"))[-2:]
    ordered = _cli("order", "widgets", "acme-repo", "acme-lib")
    shown = _said(_cli("show", "widgets"))[-2:]

    assert unranked == [
        "  acme-lib  unranked  branch main (inherited)",
        "  acme-repo  unranked  branch main (inherited)",
    ]
    assert ordered.exit_code == 0, ordered.output
    assert _said(ordered)[-2:] == ["  acme-repo  1  branch main (inherited)", "  acme-lib  2  branch main (inherited)"]
    assert shown == ["  acme-repo  1  branch main (inherited)", "  acme-lib  2  branch main (inherited)"]


@pytest.mark.usefixtures("sent")
def test_position_moves_one_repository_first_after_another_or_out_of_the_ranking(hub: HubHarness) -> None:
    _seed_second_repository(hub.client)
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-repo")
    _cli("link", "widgets", "--repository", "acme-lib")
    _cli("order", "widgets", "acme-repo", "acme-lib")

    first = _said(_cli("position", "widgets", "acme-lib", "--first"))[-2:]
    after = _said(_cli("position", "widgets", "acme-lib", "--after", "acme-repo"))[-2:]
    unranked = _said(_cli("position", "widgets", "acme-lib", "--unranked"))[-2:]

    assert first == ["  acme-lib  0  branch main (inherited)", "  acme-repo  1  branch main (inherited)"]
    assert after == ["  acme-repo  1  branch main (inherited)", "  acme-lib  2  branch main (inherited)"]
    assert unranked == ["  acme-repo  1  branch main (inherited)", "  acme-lib  unranked  branch main (inherited)"]


@pytest.mark.usefixtures("sent")
@pytest.mark.parametrize("argv", [("order", "widgets", "acme-lib"), ("position", "widgets", "acme-lib", "--first")])
def test_a_landing_order_write_that_keeps_losing_its_read_shows_the_hubs_refusal(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    _seed_second_repository(hub.client)
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-lib")

    def stale(project_id: str, *_args: Any, from_seq: int, **_kwargs: Any) -> None:
        raise LandingOrderConflict(project_id, expected=from_seq)

    monkeypatch.setattr(hub.default_adapter(ProjectPositionStore), "record_positions", stale)

    result = _cli(*argv)

    assert result.exit_code != 0
    assert "landing order of project" in result.output
    assert "changed after it was read; run it again" in result.output


@pytest.mark.usefixtures("sent")
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("position", "widgets", "acme-repo"), "exactly one of --after, --first or --unranked"),
        (("position", "widgets", "acme-repo", "--first", "--unranked"), "exactly one of"),
        (("position", "widgets", "acme-repo", "--first"), "doesn't link repository"),
        (("order", "widgets", "acme-repo"), "doesn't link repository"),
    ],
)
def test_a_landing_order_write_on_a_repository_the_project_does_not_link_is_refused(
    argv: tuple[str, ...], said: str
) -> None:
    _cli("create", "widgets")

    result = _cli(*argv)

    assert result.exit_code != 0
    assert said in result.output


@pytest.mark.usefixtures("sent")
def test_base_names_a_link_branch_get_shows_it_and_inherit_clears_it(hub: HubHarness) -> None:
    _seed_second_repository(hub.client)
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-repo")
    _cli("link", "widgets", "--repository", "acme-lib")

    based = _cli("base", "widgets", "acme-repo", "--branch", "rust-rewrite")
    shown = _said(_cli("get", "widgets"))[-2:]
    inherited = _cli("base", "widgets", "acme-repo", "--inherit", "--if-match", "2")

    assert based.exit_code == 0, based.output
    assert _said(based)[-1] == ("project widgets lands in acme-repo on branch rust-rewrite (override), at revision 2")
    assert shown == [
        "  acme-lib  unranked  branch main (inherited)",
        "  acme-repo  unranked  branch rust-rewrite (override)",
    ]
    assert inherited.exit_code == 0, inherited.output
    assert _said(inherited)[-1] == "project widgets lands in acme-repo on branch main (inherited), at revision 3"
    changes = _changes(hub, "project_repository_link")
    assert [d["field"] for c in changes[:2] for d in c["diff"]] == ["base_branch", "base_branch"]
    assert {c["door"] for c in changes[:2]} == {"cli"}


@pytest.mark.usefixtures("sent")
def test_base_json_carries_the_override_and_the_effective_branch() -> None:
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-repo")

    out = _json(_cli("base", "widgets", "acme-repo", "--branch", "dev", "--json"))

    assert (out["base_branch"], out["effective_base_branch"]) == ("dev", "dev")


@pytest.mark.parametrize(
    "argv",
    [("base", "widgets", "acme-repo"), ("base", "widgets", "acme-repo", "--branch", "dev", "--inherit")],
    ids=["neither", "both"],
)
def test_base_takes_exactly_one_of_branch_or_inherit(argv: tuple[str, ...]) -> None:
    result = CliRunner().invoke(hub_group, ["project", *argv, "--hub-url", _HUB_URL])

    assert result.exit_code == 2
    assert "exactly one of --branch or --inherit" in result.output


@pytest.mark.usefixtures("sent")
def test_base_refuses_a_name_that_is_no_git_branch_name() -> None:
    _cli("create", "widgets")
    _cli("link", "widgets", "--repository", "acme-repo")

    refused = _cli("base", "widgets", "acme-repo", "--branch", "a..b")

    assert refused.exit_code != 0
    assert "base_branch" in refused.output
