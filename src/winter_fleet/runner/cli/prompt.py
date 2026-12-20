from __future__ import annotations

import difflib
from collections.abc import Callable, Sequence
from urllib.parse import quote

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.foundation.host_record_kind import RecordKind
from winter_fleet.runner.cli.daemon import Door, RunnerDaemon, host_answers, runner_option
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.env import DEFAULT_DIR, ENV_LOCAL_API_URL, ENV_RUNNER_DIR
from winter_fleet.runner.cli.host_records import WORKSPACE, edit_record, read_answer
from winter_fleet.runner.cli.local_command import LocalCommand, packaged_prompts
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.environments.workspaces import home_workspace_id
from winter_fleet.runner.harness.workspace_prompts import (
    PACKAGED,
    WORKSPACE_PROMPT_FILENAME,
    PackagedWorkspacePrompts,
    UnknownWorkspacePromptSample,
)
from winter_fleet.runner.host_config import HostConfig, record_prompt
from winter_fleet.runner.host_records.model import HostRecord
from winter_fleet.runner.host_records.prompt import EffectiveWorkspacePrompt, PromptChange
from winter_fleet.wire.runner_host import HostWorkspaceListResponse, WorkspacePromptResponse

_PROMPT = TypeAdapter(WorkspacePromptResponse)
_WORKSPACES = TypeAdapter(HostWorkspaceListResponse)

#: Where a verb reads the host's active workspace records from.
type _WorkspaceSource = Callable[[HostConfig], Sequence[HostRecord]]


@click.group("prompt", cls=GetGroup)
def prompt_group() -> None:
    """Operator: the packaged workspace-prompt samples, and which one this runtime uses."""


_PROMPT_DIR_OPTION = click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
)


def _packaged_sample(name: str, packaged: PackagedWorkspacePrompts = PACKAGED) -> str:
    """The named sample's prose, as a CLI error naming the corpus when there is no such sample."""
    try:
        return packaged.text(name)
    except UnknownWorkspacePromptSample as exc:
        names = ", ".join(packaged.names) or "none"
        raise click.ClickException(f"no packaged sample named {name} (packaged: {names})") from exc


@prompt_group.command(
    "list", cls=LocalCommand, areas=[packaged_prompts()], collaborators={"packaged": PackagedWorkspacePrompts}
)
def prompt_list(packaged: PackagedWorkspacePrompts) -> None:
    """List the workspace-prompt samples shipped in this wheel."""
    names = packaged.names
    if not names:
        click.echo("no packaged samples")
        return
    for name in names:
        click.echo(f"{name}\t{len(packaged.text(name))} characters")


@prompt_group.command(
    "get", cls=LocalCommand, areas=[packaged_prompts()], collaborators={"packaged": PackagedWorkspacePrompts}
)
@click.argument("name")
def prompt_show(name: str, packaged: PackagedWorkspacePrompts) -> None:
    """Print packaged sample NAME's prose to stdout."""
    click.echo(_packaged_sample(name, packaged))


@prompt_group.command("install")
@click.argument("name")
@_PROMPT_DIR_OPTION
@click.option("--force", is_flag=True, help="Overwrite an existing workspace-prompt.md in the runtime root.")
@runner_option
@click.pass_context
def prompt_install(ctx: click.Context, name: str, directory: str, force: bool, runner: str | None) -> None:
    """Copy packaged sample NAME into the runtime root and point the workspace's record at the copy, which
    `prompt diff` then checks for drift. A running host takes it up at its next tick, a stopped one at its next
    start; a re-install over the copy the record already names takes effect the same way."""
    text = _packaged_sample(name)
    config, workspace = _home_record(directory, runner, _answering_host(ctx, directory, None, "prompt install"))
    destination = config.root / WORKSPACE_PROMPT_FILENAME
    if destination.exists() and not force:
        raise click.ClickException(f"{destination} already exists — pass --force to overwrite it")
    destination.write_text(text)
    named = workspace.setting("prompt_file")
    if isinstance(named, str) and named and config.root / named == destination:
        # Naming the copy again would move nothing, so no rebuild would read it: the same text inline first, so
        # both writes move the record and each leaves the sample's text in force.
        edit_record(
            ctx, WORKSPACE, directory, workspace.key, PromptChange.stating("prompt", text).body(), verb="prompt install"
        )
    body = PromptChange.stating("prompt_file", str(destination)).body()
    edit_record(ctx, WORKSPACE, directory, workspace.key, body, verb="prompt install")
    click.echo(f"installed sample {name} to {destination} and set the workspace's prompt_file")


@prompt_group.command("diff")
@click.argument("name")
@_PROMPT_DIR_OPTION
@runner_option
@click.pass_context
def prompt_diff(ctx: click.Context, name: str, directory: str, runner: str | None) -> None:
    """Diff this runtime's effective workspace prompt against packaged sample NAME.

    Effective means the prompt a new worker starts with: the one the workspace's record resolves to. Exits 1 when
    they differ, so a deploy can check a forked copy for drift."""
    sample = _packaged_sample(name)
    effective = _effective_prompt(*_home_record(directory, runner, _stored_workspaces(ctx)))
    lines = list(
        difflib.unified_diff(
            sample.splitlines(keepends=True),
            effective.prompt.splitlines(keepends=True),
            fromfile=f"packaged:{name}",
            tofile=effective.origin,
        )
    )
    if not lines:
        click.echo(f"no drift from packaged sample {name}")
        return
    click.echo("".join(lines).rstrip("\n"))
    raise SystemExit(1)


@prompt_group.command("status")
@_PROMPT_DIR_OPTION
@runner_option
@click.pass_context
def prompt_status(ctx: click.Context, directory: str, runner: str | None) -> None:
    """Report which setting of the workspace's record the effective workspace prompt comes from, and how large it is.

    Exits 1 when a setting is stated but resolves to nothing — the shape a rollback to a wheel that does not read
    the stated setting produces."""
    effective = _effective_prompt(*_home_record(directory, runner, _stored_workspaces(ctx)))
    click.echo(f"workspace prompt: {len(effective.prompt)} characters, from {effective.origin}")
    if effective.source != "default" and not effective.prompt.strip():
        raise click.ClickException(f"{effective.origin} is configured but the workspace prompt resolves to nothing")


@prompt_group.command("clear")
@_PROMPT_DIR_OPTION
@click.option(
    "--runner-url",
    "runner_url",
    default=None,
    envvar=ENV_LOCAL_API_URL,
    help="Runner local API over TCP (overrides $BZ_RUNNER_URL).",
)
@runner_option
@click.pass_context
def prompt_clear(ctx: click.Context, directory: str, runner_url: str | None, runner: str | None) -> None:
    """Return the workspace's prompt, prompt_file and prompt_package to their defaults, so it carries no standing
    prompt. Through a running host, which takes it up at its next tick, or into a stopped host's store, taken up at
    its next start."""
    workspace_id = _home_record(directory, runner, _answering_host(ctx, directory, runner_url, "prompt clear"))[1].key
    if runner_url is not None:
        with RunnerDaemon.reach("prompt clear", directory, runner_url, Door.of(ctx)) as daemon:
            route = f"/api/host/workspaces/{quote(workspace_id, safe='')}/prompt"
            response = daemon.send_to_host("delete", route)
            read_answer(daemon, response, _PROMPT, f"clear the prompt of workspace {workspace_id}")
        click.echo("workspace prompt cleared — from the host's next tick the workspace carries no standing prompt")
        return
    edit_record(ctx, WORKSPACE, directory, workspace_id, PromptChange.cleared().body(), verb="prompt clear")


def _home_record(directory: str, runner: str | None, source: _WorkspaceSource) -> tuple[RunnerConfig, HostRecord]:
    """The runner and its home workspace's record: the first workspace its bindings name that the host holds an
    active record of, else the host's first — judged against the records ``source`` reads, never the file's tables
    alone."""
    host = load_host(directory)
    try:
        config = host.runner_config(runner=runner)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    by_key = {record.key: record for record in source(host)}
    chosen = by_key.get(home_workspace_id(config.bound_workspace_ids, tuple(by_key)))
    if chosen is None:
        raise click.ClickException("the host holds no active workspace, so no workspace prompt is in force")
    return config, chosen


def _answering_host(ctx: click.Context, directory: str, runner_url: str | None, verb: str) -> _WorkspaceSource:
    """The workspaces of the host the verb writes through: the one at ``runner_url`` when given, else the running
    host over its socket, read through its routes; else the stopped host's, read from its store as its next start
    seeds them."""
    door = Door.of(ctx)

    def served(host: HostConfig) -> Sequence[HostRecord]:
        with RunnerDaemon.reach(verb, directory, runner_url, door) as daemon:
            response = daemon.send_to_host("get", "/api/host/workspaces")
            _, listing = read_answer(daemon, response, _WORKSPACES, "list workspaces")
        return [
            HostRecord(RecordKind.WORKSPACE, view.workspace_id, view.revision or 0, view.settings)
            for view in listing.items
        ]

    def stopped(host: HostConfig) -> Sequence[HostRecord]:
        from winter_fleet.runner.cli.prompt_stopped import held_workspaces

        return held_workspaces(ctx, host)

    def answering(host: HostConfig) -> Sequence[HostRecord]:
        if runner_url is not None or host_answers(host.layout.socket_path, door):
            return served(host)
        return stopped(host)

    return answering


def _stored_workspaces(ctx: click.Context) -> _WorkspaceSource:
    """The host's active workspace records as they stand once its file's tables are seeded, read through the host
    command root over its store with no write, so a live daemon is no bar."""

    def stored(host: HostConfig) -> Sequence[HostRecord]:
        from winter_fleet.runner.cli.prompt_stopped import held_workspaces

        return held_workspaces(ctx, host)

    return stored


def _effective_prompt(config: RunnerConfig, record: HostRecord) -> EffectiveWorkspacePrompt:
    """The prompt a spawn in ``record``'s workspace would read."""
    try:
        return record_prompt(record, config.root)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
