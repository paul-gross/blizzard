"""``blizzard hub project`` — operator verbs over a tenant's projects and the work sources and repositories each one
is linked to."""

from __future__ import annotations

from typing import Any

import click
from pydantic import TypeAdapter

from winter_fleet.cli.collaborators import Response
from winter_fleet.cli.get_group import GetGroup
from winter_fleet.hub.cli.checks import check_group
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.views import Listing
from winter_fleet.wire.project import (
    ProjectsListView,
    ProjectView,
    RepositoryLinksView,
    RepositoryLinkView,
    SourceLinksView,
    SourceLinkView,
)

_PROJECT = TypeAdapter(ProjectView)
_PROJECTS = TypeAdapter(ProjectsListView)
_SOURCE_LINK = TypeAdapter(SourceLinkView)
_SOURCE_LINKS = TypeAdapter(SourceLinksView)
_REPOSITORY_LINK = TypeAdapter(RepositoryLinkView)
_REPOSITORY_LINKS = TypeAdapter(RepositoryLinksView)

_IF_MATCH = click.option(
    "--if-match",
    "if_match",
    type=int,
    default=None,
    help="Refuse the change unless it is still at this revision.",
)

_COLOR = click.option(
    "--color",
    "color",
    default=None,
    metavar="NAME|#RRGGBB",
    help=(
        "The project's color on the board, by palette name or '#rrggbb' hex (quote the hex in a shell); "
        "the hub picks the least-used palette color when omitted."
    ),
)

_SOURCE = click.option("--source", "source", default=None, metavar="SOURCE", help="A work source, by id or slug.")
_REPOSITORY = click.option(
    "--repository", "repository", default=None, metavar="REPOSITORY", help="A repository, by name."
)


class ProjectListing(Listing):
    empty = "no projects"

    def line(self, row: ProjectView) -> str:
        return f"{row.slug}  {row.name}  {row.color}  {row.project_id}  r{row.revision}"


def _linked(source_links: list[SourceLinkView], repository_links: list[RepositoryLinkView]) -> list[str]:
    sources = [f"{row.name} (built in)" if row.built_in else row.slug or row.name for row in source_links]
    return [f"sources {', '.join(sources) or '-'}", *_landing_order(repository_links)]


def _landing_order(repository_links: list[RepositoryLinkView]) -> list[str]:
    """The project's repositories in landing order, as the hub lists them, each with its position or "unranked" and
    its effective base branch, inherited from the repository or the link's own."""
    if not repository_links:
        return ["repositories -"]
    return [
        "repositories, in landing order:",
        *(f"  {row.slug}  {_position(row.position)}  {_branch(row)}" for row in repository_links),
    ]


def _branch(row: RepositoryLinkView) -> str:
    """A link's effective base branch, and whether it is inherited from the repository or the link's own."""
    source = "inherited" if row.base_branch is None else "override"
    return f"branch {row.effective_base_branch} ({source})"


def _position(position: float | None) -> str:
    return "unranked" if position is None else f"{position:g}"


def _target(source: str | None, repository: str | None) -> tuple[str, str, str, TypeAdapter[Any]]:
    """The link collection, the record's name, its kind in operator words and the link's answer model, for exactly one
    of the two options."""
    if (source is None) == (repository is None):
        raise click.UsageError("name exactly one of --source or --repository")
    if source is not None:
        return "source-links", source, "work source", _SOURCE_LINK
    assert repository is not None
    return "repository-links", repository, "repository", _REPOSITORY_LINK


@click.group("project", cls=GetGroup)
def project_group() -> None:
    """Manage the tenant's projects and the work sources and repositories linked to them."""


project_group.add_command(check_group(project=True))


@project_group.command("create", cls=FleetCommand)
@click.argument("slug")
@click.option("--name", default=None, help="The project's display name; its slug when omitted.")
@click.option("--description", default="", help="What the project is for.")
@_COLOR
def project_create(cli: CliContext, slug: str, name: str | None, description: str, color: str | None) -> None:
    """Create project SLUG at revision 1, named NAME, else its slug. It draws work only from the built-in hub
    source until a work source or repository is linked to it. Refused when SLUG is another project's current slug."""
    body: dict[str, Any] = {"slug": slug, "description": description}
    if name is not None:
        body["name"] = name
    if color is not None:
        body["color"] = color
    resp = cli.post("/api/projects", "POST /projects", json_body=body, door=True)
    raw, out = cli.decode(resp, _PROJECT, "POST /projects")
    cli.show_lines(raw, f"project {out.slug} created at revision 1 — id {out.project_id}")


@project_group.command("list", cls=FleetCommand)
def project_list(cli: CliContext) -> None:
    """List the tenant's projects — slug, name, color, id, revision."""
    raw, listing, _ = cli.decode_rows(
        "/api/projects", "GET /projects", page=_PROJECTS, rows=lambda page: page.projects, key="projects"
    )
    cli.show(raw["projects"], ProjectListing(listing.projects))


@project_group.command("get", cls=FleetCommand)
@click.argument("project")
def project_show(cli: CliContext, project: str) -> None:
    """Show PROJECT — named by its id, its slug, or a slug it has left — with the work sources linked to it and the
    repositories linked to it, in landing order, each with its position or "unranked" and its base branch, inherited
    from the repository or the link's own."""
    project_op = "GET /projects/{project}"
    raw, body = cli.decode(cli.get(f"/api/projects/{project}", project_op), _PROJECT, project_op)
    sources_op = "GET /projects/{project}/source-links"
    sources_raw, sources = cli.decode(
        cli.get(f"/api/projects/{project}/source-links", sources_op), _SOURCE_LINKS, sources_op
    )
    repositories_op = "GET /projects/{project}/repository-links"
    repositories_raw, repositories = cli.decode(
        cli.get(f"/api/projects/{project}/repository-links", repositories_op), _REPOSITORY_LINKS, repositories_op
    )
    cli.show_lines(
        {
            **raw,
            "source_links": sources_raw["source_links"],
            "repository_links": repositories_raw["repository_links"],
        },
        f"{body.slug}  {body.name}  revision {body.revision}",
        f"id {body.project_id}  created {body.created_at}",
        f"color {body.color}",
        f"description {body.description or '-'}",
        *_linked(sources.source_links, repositories.repository_links),
    )


@project_group.command("edit", cls=FleetCommand)
@click.argument("project")
@click.option("--slug", default=None, help="The new slug; the one it leaves keeps naming the project.")
@click.option("--name", default=None, help="The new display name.")
@click.option("--description", default=None, help="The new description.")
@_COLOR
@_IF_MATCH
def project_edit(
    cli: CliContext,
    project: str,
    slug: str | None,
    name: str | None,
    description: str | None,
    color: str | None,
    if_match: int | None,
) -> None:
    """Change only the fields given on PROJECT; every other field keeps its value. A slug the project leaves keeps
    naming it until another project takes it. A change that leaves every field as it is writes nothing and keeps the
    revision. Refused when the new slug is another project's, or --if-match names a stale revision."""
    given = {"slug": slug, "name": name, "description": description, "color": color}
    body = {k: v for k, v in given.items() if v is not None}
    if not body:
        raise click.UsageError("nothing to change — give a field to set")
    resp = cli.patch(
        f"/api/projects/{project}",
        "PATCH /projects/{project}",
        json_body=body,
        if_match=if_match,
        door=True,
    )
    raw, out = cli.decode(resp, _PROJECT, "PATCH /projects/{project}")
    cli.show_lines(raw, f"project {out.slug} is at revision {out.revision}")


@project_group.command("link", cls=FleetCommand)
@click.argument("project")
@_SOURCE
@_REPOSITORY
@_IF_MATCH
def project_link(
    cli: CliContext, project: str, source: str | None, repository: str | None, if_match: int | None
) -> None:
    """Link PROJECT to one work source (--source) or one repository (--repository): work ingested from that source
    can belong to PROJECT, and PROJECT's work can land in that repository. A retired record can be linked; a link
    already standing, and the built-in hub source, change nothing; a link unlinked earlier is linked again."""
    collection, record, kind, answer = _target(source, repository)
    operation = f"PUT /projects/{{project}}/{collection}/{{name}}"
    resp = cli.put(
        f"/api/projects/{project}/{collection}/{record}",
        operation,
        if_match=if_match,
        door=True,
    )
    raw, _ = cli.decode(resp, answer, operation)
    cli.show_lines(raw, f"project {project} is linked to {kind} {record}")


@project_group.command("unlink", cls=FleetCommand)
@click.argument("project")
@_SOURCE
@_REPOSITORY
@_IF_MATCH
def project_unlink(
    cli: CliContext, project: str, source: str | None, repository: str | None, if_match: int | None
) -> None:
    """Unlink PROJECT from one work source (--source) or one repository (--repository): new work from that source
    no longer goes to PROJECT, and PROJECT's work no longer lands in that repository. Unlinking an unlinked link
    changes nothing; link it again to restore it. Refused for the built-in hub source, which every project draws
    from."""
    collection, record, kind, answer = _target(source, repository)
    operation = f"POST /projects/{{project}}/{collection}/{{name}}/retire"
    resp = cli.post(
        f"/api/projects/{project}/{collection}/{record}/retire",
        operation,
        if_match=if_match,
        door=True,
    )
    raw, _ = cli.decode(resp, answer, operation)
    cli.show_lines(raw, f"project {project} is unlinked from {kind} {record}")


@project_group.command("base", cls=FleetCommand)
@click.argument("project")
@click.argument("repository")
@click.option("--branch", "branch", default=None, metavar="NAME", help="The link's own integration branch.")
@click.option(
    "--inherit", "inherit", is_flag=True, default=False, help="Clear the link's branch; it inherits the repository's."
)
@_IF_MATCH
def project_base(
    cli: CliContext, project: str, repository: str, branch: str | None, inherit: bool, if_match: int | None
) -> None:
    """Set the branch PROJECT's chunks start from and land into in REPOSITORY (--branch), or clear it so the link
    inherits the repository's base branch again (--inherit). Whether the branch exists is not checked. Setting the
    branch the link already has writes nothing. Refused for a repository PROJECT does not link, or a name that is no
    git branch name."""
    if (branch is None) == (not inherit):
        raise click.UsageError("give exactly one of --branch or --inherit")
    resp = cli.patch(
        f"/api/projects/{project}/repository-links/{repository}",
        "PATCH /projects/{project}/repository-links/{repository}",
        json_body={"base_branch": branch},
        if_match=if_match,
        door=True,
    )
    raw, out = cli.decode(resp, _REPOSITORY_LINK, "PATCH /projects/{project}/repository-links/{repository}")
    cli.show_lines(raw, f"project {project} lands in {out.slug} on {_branch(out)}, at revision {out.revision}")


def _show_order(cli: CliContext, project: str, resp: Response, operation: str) -> None:
    raw, body = cli.decode(resp, _REPOSITORY_LINKS, operation)
    cli.show_lines(raw, f"project {project}", *_landing_order(body.repository_links))


@project_group.command("order", cls=FleetCommand)
@click.argument("project")
@click.argument("repositories", nargs=-1, required=True)
def project_order(cli: CliContext, project: str, repositories: tuple[str, ...]) -> None:
    """Set PROJECT's whole landing order: REPOSITORIES, each by id or slug, land first to last, and every other
    repository PROJECT links becomes unranked, landing after them by slug. Setting the order PROJECT already has
    writes nothing. Refused for a repository PROJECT does not link."""
    resp = cli.put(
        f"/api/projects/{project}/landing-order",
        "PUT /projects/{project}/landing-order",
        json_body={"repositories": list(repositories)},
        door=True,
    )
    _show_order(cli, project, resp, "PUT /projects/{project}/landing-order")


@project_group.command("position", cls=FleetCommand)
@click.argument("project")
@click.argument("repository")
@click.option("--after", "after", default=None, metavar="REPOSITORY", help="Land just after this ranked repository.")
@click.option("--first", "first", is_flag=True, default=False, help="Land before every other repository.")
@click.option("--unranked", "unranked", is_flag=True, default=False, help="Rank it no longer; it lands by slug.")
def project_position(
    cli: CliContext, project: str, repository: str, after: str | None, first: bool, unranked: bool
) -> None:
    """Move REPOSITORY in PROJECT's landing order: just after a ranked repository (--after), to the front (--first),
    or out of the ranking (--unranked). Refused for a repository PROJECT does not link."""
    if sum((after is not None, first, unranked)) != 1:
        raise click.UsageError("give exactly one of --after, --first or --unranked")
    body: dict[str, Any] = {"repository": repository, "after_repository": after, "unranked": unranked}
    resp = cli.post(
        f"/api/projects/{project}/landing-order/position",
        "POST /projects/{project}/landing-order/position",
        json_body=body,
        door=True,
    )
    _show_order(cli, project, resp, "POST /projects/{project}/landing-order/position")
