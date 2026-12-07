"""``blizzard runner add`` / ``retire`` — add a runner to a registered host, or retire one from it, under the host's
own credential. Each reaches a running host through its routes, and writes a stopped host's store directly
(:mod:`blizzard.runner.cli.runners_stopped`, imported only then); neither writes ``.env`` or the host file."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

import click
from pydantic import TypeAdapter

from blizzard.cli.collaborators import Response
from blizzard.cli.refusal import refusal_of
from blizzard.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from blizzard.runner.cli.daemon import Door, RunnerDaemon, host_answers
from blizzard.runner.cli.directory import load_host
from blizzard.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from blizzard.runner.config import SCAFFOLD_AGENTS, ProjectBinding
from blizzard.runner.config_table import ConfigError
from blizzard.runner.host_config import SCAFFOLD_SUBSCRIPTION, HostConfig, bindings_for
from blizzard.runner.hub.client import HostRefusalReason, HostRefused
from blizzard.runner.hub.token_file import ENV_FILENAME
from blizzard.wire.runner_host import (
    HostRunnerListResponse,
    HostRunnerRetiredView,
    HostRunnerView,
    HostSubscriptionListResponse,
    HostWorkspaceListResponse,
)

DIR_OPTION = click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Host directory (overrides $BZ_RUNNER_DIR).",
)


@click.command("add")
@click.argument("name")
@DIR_OPTION
@click.option(
    "--project",
    "projects",
    multiple=True,
    required=True,
    metavar="PROJECT",
    help="A project the runner serves, by id or slug; repeat for several.",
)
@click.option(
    "--workspace",
    "workspaces",
    multiple=True,
    metavar="WORKSPACE",
    help="The host's workspace each --project runs in: once for all of them, or once per --project in order. "
    "Default: the host's only workspace.",
)
@click.option(
    "--agents",
    "agents",
    multiple=True,
    type=click.IntRange(min=1),
    metavar="N",
    help=f"How many agents the runner runs at once, shared by every --project: once for the count, or once per "
    f"--project to sum them into it. Default: {SCAFFOLD_AGENTS}.",
)
@click.pass_context
def add(
    ctx: click.Context,
    name: str,
    directory: str,
    projects: tuple[str, ...],
    workspaces: tuple[str, ...],
    agents: tuple[int, ...],
) -> None:
    """Add runner NAME to this registered host at its hub and record it in the host store, through a running host's
    socket or into a stopped host's store; neither `.env` nor the host file is written.

    Refused, with nothing added, on a host holding no host token, when NAME is another runner's, when a
    --workspace is not one the host holds an active record of, or when the host's key cannot seal the runner's
    token."""
    config = load_host(directory)
    token = _host_token(config)
    door = Door.of(ctx)
    if host_answers(config.layout.socket_path, door):
        _add_on_running_host(config, door, name, projects, workspaces, agents)
        return
    from blizzard.runner.cli.runners_stopped import add_on_stopped_host

    add_on_stopped_host(ctx, config, door, name, token, projects, workspaces, agents)


def new_runner(
    workspace_ids: Sequence[str],
    subscription_slugs: Collection[str],
    projects: tuple[str, ...],
    workspaces: tuple[str, ...],
    agents: tuple[int, ...],
) -> tuple[tuple[ProjectBinding, ...], dict[str, object]]:
    """The new runner's bindings and first settings, judged against the host's active workspace ids and subscription
    slugs."""
    try:
        bindings = bindings_for(workspace_ids, projects, workspaces)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    settings: dict[str, object] = {"agents": _runner_agents(projects, agents)}
    if SCAFFOLD_SUBSCRIPTION.slug in subscription_slugs:
        settings["subscription"] = SCAFFOLD_SUBSCRIPTION.slug
    return bindings, settings


def _add_on_running_host(
    config: HostConfig,
    door: Door,
    name: str,
    projects: tuple[str, ...],
    workspaces: tuple[str, ...],
    agents: tuple[int, ...],
) -> None:
    with RunnerDaemon.reach("add", str(config.root), None, door) as daemon:
        _, held = daemon.decode_answer(
            daemon.get_from_host("/api/host/workspaces"), TypeAdapter(HostWorkspaceListResponse)
        )
        _, declared = daemon.decode_answer(
            daemon.get_from_host("/api/host/subscriptions"), TypeAdapter(HostSubscriptionListResponse)
        )
        bindings, settings = new_runner(
            [item.workspace_id for item in held.items],
            {item.slug for item in declared.items},
            projects,
            workspaces,
            agents,
        )
        body = {
            "name": name,
            "projects": [{"project": b.project, "workspace": b.workspace} for b in bindings],
            "settings": settings,
        }
        response = daemon.send_to_host("post", "/api/host/runners", json_body=body)
        if not response.is_success:
            raise click.ClickException(
                f"the running host at {daemon.where} did not add runner {name}: {refused(response)}"
            )
        _, view = daemon.decode_answer(response, TypeAdapter(HostRunnerView))
        where = daemon.where
    click.echo(
        f"added runner {name} ({view.runner_id}) at {config.hub_url} through the running host at {where}; it starts "
        "the runner at its next tick"
    )


@click.command("retire")
@DIR_OPTION
@click.option(
    "--runner",
    "runner",
    required=True,
    help="The host's runner to retire, by name or id; one the store holds retired, by id.",
)
@click.option("--force", is_flag=True, help="Retire it even while it holds chunks, releasing them.")
@click.pass_context
def retire(ctx: click.Context, directory: str, runner: str, force: bool) -> None:
    """Retire one of this registered host's runners at its hub, then record it retired in the host store. Retirement is
    final. Its identity, settings and history are kept. A running host is asked over its socket and drains the runner
    at its next tick; a stopped host's store is written directly. Neither `.env` nor the host file is written: a
    `[[runner]]` of a retired runner is no longer read, and the host warns of it until it is removed.

    Refused, with nothing retired, on a host holding no host token, or while the runner holds chunks unless --force
    releases them."""
    config = load_host(directory)
    token = _host_token(config)
    door = Door.of(ctx)
    if host_answers(config.layout.socket_path, door):
        _retire_on_running_host(config, door, runner, force)
        return
    from blizzard.runner.cli.runners_stopped import retire_on_stopped_host

    retire_on_stopped_host(ctx, config, door, token, runner, force)


def _retire_on_running_host(config: HostConfig, door: Door, runner: str, force: bool) -> None:
    with RunnerDaemon.reach("retire", str(config.root), None, door) as daemon:
        _, listed = daemon.decode_answer(daemon.get_from_host("/api/host/runners"), TypeAdapter(HostRunnerListResponse))
        matched = [
            item for item in listed.items if item.runner_id is not None and runner in (item.name, item.runner_id)
        ]
        if len(matched) != 1:
            named = ", ".join(f"{item.name} ({item.runner_id or 'no id'})" for item in listed.items) or "none"
            held = "holds several runners of that name" if matched else f"holds no runner {runner!r}"
            raise click.ClickException(f"the running host at {daemon.where} {held}: {named}")
        target = matched[0]
        response = daemon.send_to_host(
            "post", f"/api/host/runners/{target.runner_id}/retire", json_body={"force": force}
        )
        if not response.is_success:
            raise click.ClickException(
                f"the running host at {daemon.where} did not retire runner {target.name}: {refused(response)}"
            )
        _, view = daemon.decode_answer(response, TypeAdapter(HostRunnerRetiredView))
        where = daemon.where
    if view.already:
        click.echo(f"runner {target.name} ({target.runner_id}) is already retired on the running host at {where}")
        return
    click.echo(
        f"retired runner {target.name} ({target.runner_id}) at {config.hub_url}{released(view.released_chunk_ids)} "
        f"through the running host at {where}; it drains the runner at its next tick"
    )


def released(chunk_ids: Sequence[str]) -> str:
    return f", releasing {', '.join(chunk_ids)}" if chunk_ids else ""


def problems(problems: Mapping[str, str]) -> str:
    return "; ".join(f"{key}: {why}" for key, why in sorted(problems.items()))


def refused(response: Response) -> str:
    """The host's refusal, in words: its message — naming each failing setting — and its type."""
    refusal = refusal_of(response)
    kind = f" ({refusal.type})" if refusal.type else ""
    return f"{refusal.message or 'no reason given'}{kind}"


def _host_token(config: HostConfig) -> str:
    """The host's own token, or the refusal naming how a host gets one."""
    if not config.host_token.value:
        raise click.ClickException(
            f"this host holds no host token ({HOST_TOKEN_VARIABLE}), so it cannot add or retire runners at its hub: "
            f"register it with `blizzard runner init {config.root}`, or add it with "
            f"`blizzard hub runner-host add <name> --hub-url {config.hub_url}` and put the printed line in "
            f"{config.root / ENV_FILENAME}"
        )
    return config.host_token.value


def _runner_agents(projects: tuple[str, ...], agents: tuple[int, ...]) -> int:
    """The runner's agent count: the one --agents, or the sum of one per --project."""
    if not agents:
        return SCAFFOLD_AGENTS
    if len(agents) == 1:
        return agents[0]
    if len(agents) != len(projects):
        raise click.ClickException(f"give --agents once, or once per --project ({len(projects)})")
    return sum(agents)


def host_refused(answer: HostRefused, hub: str, act: str) -> str:
    if answer.reason is HostRefusalReason.NOT_FOUND:
        return (
            f"the hub at {hub} answered not-found, so it did not {act}: the runner does not stand under this host, "
            f"or the hub predates hosts ({answer.detail})"
        )
    return (
        f"the hub at {hub} refuses this host's token, so it did not {act}: re-register the host with "
        f"`blizzard runner init`, or mint it a new token with `blizzard hub runner-host enroll <host_id> --hub-url "
        f"{hub}` ({answer.detail})"
    )
