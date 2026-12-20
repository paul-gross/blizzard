"""``blizzard hub repo`` — operator verbs over repository records."""

from __future__ import annotations

from typing import Any

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.hub.cli.checks import check_group
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.views import Listing
from winter_fleet.wire.repository import RepositoriesListView, RepositorySummary

_REPOSITORY = TypeAdapter(RepositorySummary)
_REPOSITORIES = TypeAdapter(RepositoriesListView)

#: Each field ``--clear`` names, by the request field it clears.
_CLEARS = {"park-timeout": "park_timeout_hours", "no-ci-grace": "no_ci_grace_seconds"}
_CLEARABLE = click.Choice(list(_CLEARS))
_POLICY = click.option(
    "--policy",
    "policy",
    default=None,
    metavar="POLICY",
    help="How the repository's changes land: merge-on-checks (the default for a new repository).",
)
_PARK_TIMEOUT = click.option(
    "--park-timeout",
    "park_timeout",
    type=int,
    default=None,
    metavar="HOURS",
    help="How long a parked change may wait, in hours; only a parked repository takes one.",
)
_NO_CI_GRACE = click.option(
    "--no-ci-grace",
    "no_ci_grace",
    type=int,
    default=None,
    metavar="SECONDS",
    help="How long a commit whose checks read empty waits before it escalates, in seconds.",
)
_ALLOW_NO_CI = click.option("--allow-no-ci/--no-allow-no-ci", default=None, help="Allow landing when CI is absent.")
_HISTORY = click.option(
    "--history",
    type=click.Choice(["any", "linear", "single-commit"]),
    default=None,
    help="Required commit history shape; defaults to any.",
)
_IF_MATCH = click.option(
    "--if-match",
    "if_match",
    type=int,
    default=None,
    help="Refuse the change unless the repository is still at this revision.",
)


def _state(row: RepositorySummary) -> str:
    return "retired" if row.retired else "enabled"


class RepoListing(Listing):
    empty = "no repositories yet"

    def line(self, row: RepositorySummary) -> str:
        return (
            f"{row.slug}  {row.name}  {row.repository_id}  r{row.revision}  {_state(row)}  "
            f"{row.owner}/{row.repo}  {row.base_branch}  history {row.history}"
        )


@click.group("repo", cls=GetGroup)
def repo_group() -> None:
    """Manage the tenant's repository records."""


repo_group.add_command(check_group(project=False))


@repo_group.command("create", cls=FleetCommand)
@click.argument("slug")
@click.option("--name", default=None, help="The repository's display name; its slug when omitted.")
@click.option("--forge", "forge", default=None, help="The forge the repository is on, by id or slug.")
@click.option("--owner", required=True, help="The repository's owner on the forge.")
@click.option("--repo", "repo", required=True, help="The repository's name on the forge.")
@click.option("--base-branch", "base_branch", required=True, help="The branch work lands on.")
@click.option(
    "--credential", "credential", default=None, help="The credential the repository acts with, by id or slug."
)
@_POLICY
@_PARK_TIMEOUT
@_NO_CI_GRACE
@_ALLOW_NO_CI
@_HISTORY
def repo_create(
    cli: CliContext,
    slug: str,
    name: str | None,
    forge: str | None,
    owner: str,
    repo: str,
    base_branch: str,
    credential: str | None,
    policy: str | None,
    park_timeout: int | None,
    no_ci_grace: int | None,
    allow_no_ci: bool | None,
    history: str | None,
) -> None:
    """Add repository SLUG at revision 1, named NAME, else its slug, on the forge --forge names, acting with the
    credential --credential names.

    Refused when no --forge names the forge or no --credential the credential, when SLUG is another repository's
    current slug, when the forge, owner and repo are already taken — a retired repository keeps its claim — when the
    credential is unknown, retired or of another forge, or when the forge cannot honour --policy. The hub resolves a
    chunk's commits against the record on its next deliver."""
    body = {
        "slug": slug,
        **({} if name is None else {"name": name}),
        **({} if forge is None else {"forge": forge}),
        "owner": owner,
        "repo": repo,
        "base_branch": base_branch,
        **({} if credential is None else {"credential": credential}),
        **_landing(policy, park_timeout),
        **({} if no_ci_grace is None else {"no_ci_grace_seconds": no_ci_grace}),
        **({} if allow_no_ci is None else {"allow_no_ci": allow_no_ci}),
        **({} if history is None else {"history": history}),
    }
    resp = cli.post("/api/repositories", "POST /repositories", json_body=body, door=True)
    raw, out = cli.decode(resp, _REPOSITORY, "POST /repositories")
    cli.show_lines(raw, f"repository {out.slug} created at revision 1 — id {out.repository_id}")


@repo_group.command("list", cls=FleetCommand)
@click.option(
    "--include-retired", "include_retired", is_flag=True, default=False, help="Also list retired repositories."
)
def repo_list(cli: CliContext, include_retired: bool) -> None:
    """List every repository — slug, name, id, revision, state, owner/repo, base branch."""
    params = {"include_retired": "true"} if include_retired else None
    raw, listing, _ = cli.decode_rows(
        "/api/repositories",
        "GET /repositories",
        page=_REPOSITORIES,
        rows=lambda page: page.repositories,
        key="repositories",
        params=params,
    )
    cli.show(raw["repositories"], RepoListing(listing.repositories))


@repo_group.command("get", cls=FleetCommand)
@click.argument("repository")
def repo_show(cli: CliContext, repository: str) -> None:
    """Show REPOSITORY — named by its id, its slug, or a slug it has left — with its fields, revision, and who created
    it and when."""
    resp = cli.get(f"/api/repositories/{repository}", "GET /repositories/{repository}")
    raw, body = cli.decode(resp, _REPOSITORY, "GET /repositories/{repository}")
    cli.show_lines(
        raw,
        f"{body.slug}  {body.name}  revision {body.revision}  {_state(body)}",
        f"id {body.repository_id}",
        f"forge {body.forge_slug}  {body.owner}/{body.repo}",
        f"base_branch {body.base_branch}  credential {body.credential_slug}",
        f"policy {body.landing_policy}{_timeout(body)}  allow no CI {body.allow_no_ci}{_grace(body)}",
        f"history {body.history}",
        f"created {body.created_at} by {body.created_by}",
    )


@repo_group.command("edit", cls=FleetCommand)
@click.argument("repository")
@click.option("--slug", default=None, help="The new slug; the one it leaves keeps naming the repository.")
@click.option("--name", default=None, help="The new display name.")
@click.option("--forge", "forge", default=None, help="The forge to move the repository to, by id or slug.")
@click.option("--owner", default=None, help="The new owner.")
@click.option("--repo", "repo", default=None, help="The new repository name on the forge.")
@click.option("--base-branch", "base_branch", default=None, help="The new base branch.")
@click.option("--credential", "credential", default=None, help="The credential to act with, by id or slug.")
@_POLICY
@_PARK_TIMEOUT
@_NO_CI_GRACE
@_ALLOW_NO_CI
@_HISTORY
@click.option(
    "--clear",
    "clear",
    multiple=True,
    type=_CLEARABLE,
    help="Clear a field; repeatable. Clearing park-timeout or no-ci-grace sets it back to its default.",
)
@_IF_MATCH
def repo_edit(
    cli: CliContext,
    repository: str,
    slug: str | None,
    name: str | None,
    forge: str | None,
    owner: str | None,
    repo: str | None,
    base_branch: str | None,
    credential: str | None,
    policy: str | None,
    park_timeout: int | None,
    no_ci_grace: int | None,
    allow_no_ci: bool | None,
    history: str | None,
    clear: tuple[str, ...],
    if_match: int | None,
) -> None:
    """Change only the fields given on REPOSITORY; every other field keeps its value.

    A slug the repository leaves keeps naming it until another repository takes it. A change that leaves every field
    as it is writes nothing and keeps the revision. Refused when the new slug is another repository's, a field is
    given both a value and --clear, or --if-match names a stale revision."""
    given = {
        "slug": slug,
        "name": name,
        "forge": forge,
        "owner": owner,
        "repo": repo,
        "base_branch": base_branch,
        "credential": credential,
        **_landing(policy, park_timeout),
        "no_ci_grace_seconds": no_ci_grace,
        **({} if allow_no_ci is None else {"allow_no_ci": allow_no_ci}),
        "history": history,
    }
    body: dict[str, Any] = {k: v for k, v in given.items() if v is not None}
    for field in clear:
        key = _CLEARS[field]
        if key in body:
            raise click.UsageError(f"--{field} and --clear {field} contradict each other")
        body[key] = None
    if not body:
        raise click.UsageError("nothing to change — give a field to set or --clear")
    resp = cli.patch(
        f"/api/repositories/{repository}",
        "PATCH /repositories/{repository}",
        json_body=body,
        if_match=if_match,
        door=True,
    )
    raw, out = cli.decode(resp, _REPOSITORY, "PATCH /repositories/{repository}")
    cli.show_lines(raw, f"repository {out.slug} is at revision {out.revision}")


def _landing(policy: str | None, park_timeout: int | None) -> dict[str, Any]:
    """The landing fields of a write body, for the options given."""
    stated: dict[str, Any] = {}
    if policy is not None:
        stated["landing_policy"] = policy
    if park_timeout is not None:
        stated["park_timeout_hours"] = park_timeout
    return stated


def _timeout(body: RepositorySummary) -> str:
    hours = body.park_timeout_hours
    return "" if hours is None else f"  park timeout {hours}h"


def _grace(body: RepositorySummary) -> str:
    seconds = body.no_ci_grace_seconds
    return "" if seconds is None else f"  no-CI grace {seconds}s"


@repo_group.command("retire", cls=FleetCommand)
@click.argument("repository")
@_IF_MATCH
def repo_retire(cli: CliContext, repository: str, if_match: int | None) -> None:
    """Retire REPOSITORY: it leaves the default list and keeps its coordinate, so no other repository takes it."""
    _set_lifecycle(cli, repository, "retire", if_match)


@repo_group.command("enable", cls=FleetCommand)
@click.argument("repository")
@_IF_MATCH
def repo_enable(cli: CliContext, repository: str, if_match: int | None) -> None:
    """Re-enable a retired REPOSITORY. Refused while its credential's secret is retired."""
    _set_lifecycle(cli, repository, "enable", if_match)


def _set_lifecycle(cli: CliContext, repository: str, verb: str, if_match: int | None) -> None:
    operation = f"POST /repositories/{{repository}}/{verb}"
    resp = cli.post(f"/api/repositories/{repository}/{verb}", operation, if_match=if_match, door=True)
    raw, body = cli.decode(resp, _REPOSITORY, operation)
    cli.show_lines(raw, f"repository {body.slug} is now {_state(body)} at revision {body.revision}")
