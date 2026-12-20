"""Named check commands on repositories, project workspaces and project repository links."""

from collections.abc import Callable
from typing import Any

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.foundation.check_definitions import valid_check_slug
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.wire.check_definitions import CheckCollection, EffectiveCheck

_CHECKS = TypeAdapter(CheckCollection)
_REVISION = click.option(
    "--if-match", type=click.IntRange(min=0), help="Require this check collection revision (default: read it first)."
)
_POLICY = click.option("--policy", type=click.Choice(["always", "changed"]), help="Workspace checks only allow always.")


def _key(value: str) -> str:
    if not value or not all(c.isascii() and (c.isalnum() or c in "-_") for c in value):
        raise click.BadParameter("expected an id or slug")
    return value


def _slug(value: str) -> str:
    if not valid_check_slug(value):
        raise click.BadParameter("expected a check slug, e.g. test or type-check")
    return value


def _read(cli: CliContext, path: str) -> tuple[Any, CheckCollection]:
    operation = f"GET {path}"
    return cli.decode(cli.get(path, operation), _CHECKS, operation)


def _revision(cli: CliContext, path: str, if_match: int | None) -> int:
    return if_match if if_match is not None else _read(cli, path)[1].revision


def _line(row: EffectiveCheck) -> str:
    source = f"{row.source} (override)" if row.overrides else row.source
    return f"{row.slug}  {row.policy}  {source}  {row.command}"


def check_group(*, project: bool) -> click.Group:
    """Use the same verbs for each scope, exposing link selection only under project."""
    group = GetGroup(
        "check",
        help="Manage workspace checks or --repo link overrides." if project else "Manage repository checks.",
    )
    owner_arg = click.argument("owner", metavar="PROJECT" if project else "REPOSITORY", type=_key)

    def scope[F: Callable[..., None]](callback: F) -> F:
        if project:
            callback = click.option(
                "--repo", "--repository", type=_key, metavar="REPOSITORY", help="Target this project's repository link."
            )(callback)
        return callback

    def path_for(owner: str, repo: str | None) -> str:
        if not project:
            return f"/api/repositories/{owner}/checks"
        if repo is not None:
            return f"/api/projects/{owner}/repository-links/{repo}/checks"
        return f"/api/projects/{owner}/checks"

    @group.command("list", cls=FleetCommand)
    @owner_arg
    @scope
    def list_checks(cli: CliContext, owner: str, repo: str | None = None) -> None:
        """List effective checks. JSON includes revision, local definitions and effective checks."""
        raw, checks = _read(cli, path_for(owner, repo))
        rows = [_line(row) for row in checks.effective]
        cli.show_lines(raw, f"checks  revision {checks.revision}", *(rows or ["no checks defined"]))

    @group.command("get", cls=FleetCommand)
    @owner_arg
    @click.argument("slug", type=_slug)
    @scope
    def get_check(cli: CliContext, owner: str, slug: str, repo: str | None = None) -> None:
        """Show the effective command, policy and source for SLUG."""
        path = path_for(owner, repo)
        _, _, rows = cli.decode_rows(
            path, f"GET {path}", page=_CHECKS, rows=lambda checks: checks.effective, key="effective"
        )
        for raw, row in rows:
            if row.slug == slug:
                cli.show_lines(raw, _line(row))
                return
        raise click.ClickException(f"No effective check named {slug}.")

    @group.command("add", cls=FleetCommand)
    @owner_arg
    @click.argument("slug", type=_slug)
    @scope
    @click.option("--command", required=True, help="Shell command to run noninteractively.")
    @_POLICY
    @_REVISION
    def add_check(
        cli: CliContext,
        owner: str,
        slug: str,
        command: str,
        policy: str | None,
        if_match: int | None,
        repo: str | None = None,
    ) -> None:
        """Add a local check (default: always). Adding an inherited slug overrides it."""
        path = path_for(owner, repo)
        body = {"slug": slug, "command": command, "policy": policy or "always"}
        operation = f"POST {path}"
        response = cli.post(path, operation, json_body=body, if_match=_revision(cli, path, if_match), door=True)
        raw, checks = cli.decode(response, _CHECKS, operation)
        cli.show_lines(raw, f"check {slug} added at revision {checks.revision}")

    @group.command("edit", cls=FleetCommand)
    @owner_arg
    @click.argument("slug", type=_slug)
    @scope
    @click.option("--command", help="Replace the shell command.")
    @_POLICY
    @_REVISION
    def edit_check(
        cli: CliContext,
        owner: str,
        slug: str,
        command: str | None,
        policy: str | None,
        if_match: int | None,
        repo: str | None = None,
    ) -> None:
        """Change a local definition, preserving any omitted command or policy."""
        if command is None and policy is None:
            raise click.UsageError("provide --command or --policy")
        path = path_for(owner, repo)
        _, current = _read(cli, path)
        if if_match is not None and if_match != current.revision:
            raise click.ClickException(f"Expected revision {if_match}, found {current.revision}. Reload the checks.")
        local = next((row for row in current.local if row.slug == slug), None)
        if local is None:
            raise click.ClickException(f"No local check named {slug}. Use add to create a definition or override.")
        body = {
            "slug": slug,
            "command": local.command if command is None else command,
            "policy": str(local.policy) if policy is None else policy,
        }
        operation = f"PUT {path}/{slug}"
        response = cli.put(f"{path}/{slug}", operation, json_body=body, if_match=current.revision, door=True)
        raw, checks = cli.decode(response, _CHECKS, operation)
        cli.show_lines(raw, f"check {slug} edited at revision {checks.revision}")

    @group.command("remove", cls=FleetCommand)
    @owner_arg
    @click.argument("slug", type=_slug)
    @scope
    @_REVISION
    def remove_check(cli: CliContext, owner: str, slug: str, if_match: int | None, repo: str | None = None) -> None:
        """Remove a local check. Removing an override restores inheritance."""
        path = path_for(owner, repo)
        operation = f"DELETE {path}/{slug}"
        response = cli.delete(f"{path}/{slug}", operation, if_match=_revision(cli, path, if_match), door=True)
        raw, checks = cli.decode(response, _CHECKS, operation)
        cli.show_lines(raw, f"check {slug} removed at revision {checks.revision}")

    return group
