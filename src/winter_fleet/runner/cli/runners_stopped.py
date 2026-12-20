"""``runner add`` and ``retire`` on a stopped host: the host command root opened over its store with the stopped
host's runner service beside it, the verb's writes run under the store write guard inside it."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.foundation.roles import dto
from winter_fleet.runner import wiring as runner_wiring
from winter_fleet.runner.cli.daemon import Door
from winter_fleet.runner.cli.host_command_root import borrowed, host_command_root
from winter_fleet.runner.cli.recorded_host import recorded_host_of
from winter_fleet.runner.cli.runners import host_refused, new_runner, problems, released
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.cli.store_guard import StoreVerdict, resolve_runner, store_refusal, store_write_guard
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_file_runners import HostFileRunners
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_record_seed import HostRecordReads, HostRecordSeed
from winter_fleet.runner.hosting.model import CLI, OPERATOR
from winter_fleet.runner.hosting.ports import HostKeyUnusable, IHostRunnerHub
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.hosting.service import (
    HostedRunnerService,
    HostRunnerHubRefused,
    NewRunner,
    RunnerSettingsInvalid,
)
from winter_fleet.runner.hub.client import HostRunnerRetireRefused, HubClientError, RunnerAddRefused


@dataclass(frozen=True)
class _StoppedHost:
    """What a stopped host's runner verbs act through, resolved from its command root."""

    roster: IReadHostRoster
    file_runners: HostFileRunners
    seed: HostRecordSeed
    reads: HostRecordReads
    service: HostedRunnerService


@contextmanager
def _stopped_host(ctx: click.Context, config: HostConfig, token: str) -> Generator[_StoppedHost]:
    """The host command root over ``config``'s store, its runner service asking the hub under the host's ``token``
    through the invoker's host clients; closed on exit, on failure too."""
    with (
        InitCollaborators.of(ctx).host_clients(config.hub_url) as host_clients,
        host_command_root(
            config,
            clock=CliCollaborators.of(ctx).wall_clock,
            environ=os.environ,
            collaborators={
                "roster": IReadHostRoster,
                "file_runners": HostFileRunners,
                "seed": HostRecordSeed,
                "reads": HostRecordReads,
                "service": HostedRunnerService,
            },
            areas=(runner_wiring.register_stopped_host_runner_service,),
            values=(borrowed(IHostRunnerHub, host_clients(token)),),
        ) as opened,
    ):
        yield _StoppedHost(
            roster=cast(IReadHostRoster, opened["roster"]),
            file_runners=cast(HostFileRunners, opened["file_runners"]),
            seed=cast(HostRecordSeed, opened["seed"]),
            reads=cast(HostRecordReads, opened["reads"]),
            service=cast(HostedRunnerService, opened["service"]),
        )


def add_on_stopped_host(
    ctx: click.Context,
    config: HostConfig,
    door: Door,
    name: str,
    token: str,
    projects: tuple[str, ...],
    workspaces: tuple[str, ...],
    agents: tuple[int, ...],
) -> None:
    """Add runner ``name`` at the hub and into the stopped host's store, judged against the store's records."""
    hub = config.hub_url
    with (
        _stopped_host(ctx, config, token) as host,
        store_write_guard(config, action=f"add runner {name}", door=door, roster=host.roster, refuse_foreign=True),
    ):
        # The file's runners hosted first, as the host's next start would, so the new runner's hosted row leaves none
        # of them unhosted; its workspaces and subscriptions seeded, so the runner is judged against their records.
        host.file_runners.host(click.echo)
        host.seed.seed()
        recorded = recorded_host_of(host.reads)
        workspace_ids = [workspace.id for workspace in recorded.workspaces]
        bindings, settings = new_runner(
            workspace_ids,
            {subscription.slug for subscription in recorded.subscriptions},
            projects,
            workspaces,
            agents,
        )
        new = NewRunner.of(name, [(b.project, b.workspace) for b in bindings], settings, workspaces=workspace_ids)
        try:
            added = host.service.add(new, actor=OPERATOR, door=CLI)
        except RunnerSettingsInvalid as exc:
            raise click.ClickException(f"runner {name} was not added: {problems(exc.problems)}") from exc
        except HostKeyUnusable as exc:
            raise click.ClickException(f"runner {name} was not added: {exc.reason}") from exc
        except HostRunnerHubRefused as exc:
            raise click.ClickException(host_refused(exc.refused, hub, f"add runner {name}")) from exc
        except RunnerAddRefused as exc:
            raise click.ClickException(f"the hub at {hub} refused to add runner {name}: {exc.detail}") from exc
        except HubClientError as exc:
            raise click.ClickException(f"cannot add runner {name} at the hub at {hub}: {exc}") from exc
    click.echo(
        f"added runner {name} ({added.runner_id}) at {hub} into the stopped host's store at {config.db_url}; it "
        "starts at the host's next start"
    )


def retire_on_stopped_host(
    ctx: click.Context, config: HostConfig, door: Door, token: str, runner: str, force: bool
) -> None:
    """Retire ``runner`` at the hub, then record it retired in the stopped host's store."""
    hub = config.hub_url
    with _stopped_host(ctx, config, token) as host:
        target = _retiring(config, runner, host.roster)
        with store_write_guard(
            config,
            action=f"retire runner {target.name}",
            door=door,
            roster=host.roster,
            refuse_foreign=False,
        ) as verdict:
            _hosting(target, verdict, host.roster, lambda: host.file_runners.host(click.echo))
            held = host.service.held(target.runner_id)
            if held is None:
                raise click.ClickException(f"the store does not hold runner {target.runner_id}")
            try:
                retired = host.service.retire(held, force=force, actor=OPERATOR, door=CLI)
            except HostRunnerHubRefused as exc:
                raise click.ClickException(
                    host_refused(exc.refused, hub, f"retire runner {target.name} ({target.runner_id})")
                ) from exc
            except HostRunnerRetireRefused as exc:
                raise click.ClickException(
                    f"the hub refused to retire runner {target.name} ({target.runner_id}): {exc.detail}"
                ) from exc
            except HubClientError as exc:
                raise click.ClickException(f"cannot retire runner {target.name} at the hub at {hub}: {exc}") from exc
    if retired.already:
        click.echo(f"runner {target.name} ({target.runner_id}) is already retired in the stopped host's store")
    else:
        click.echo(
            f"retired runner {target.name} ({target.runner_id}) at {hub}{released(retired.released_chunk_ids)}, and "
            "recorded it retired in the stopped host's store"
        )
    if target.configured:
        click.echo(f"its [[runner]] in {config.config_path} is no longer read — remove it")


def _hosting(target: _Retiring, verdict: StoreVerdict, roster: IReadHostRoster, host_file: Callable[[], None]) -> None:
    """Make the stopped host's store hold ``target`` before it is retired: the file's runners hosted as the host's next
    start would. A store judged foreign is not taken up, and refuses unless it already hosts the runner."""
    if verdict.foreign is not None:
        if target.runner_id in roster.read().hosted:
            return
        raise click.ClickException(store_refusal(verdict) or f"the store does not hold runner {target.runner_id}")
    host_file()


@dto
@dataclass(frozen=True)
class _Retiring:
    """The runner ``retire`` acts on: its name and hub id, and whether the host file still configures it."""

    name: str
    runner_id: str
    configured: bool


def _retiring(config: HostConfig, runner: str, roster: IReadHostRoster) -> _Retiring:
    """The runner ``runner`` names: one the host file configures or the store hosts, by name or id, else one the store
    holds retired, by id — so its retire reports it retired already."""
    try:
        entry = resolve_runner(config, runner, roster)
    except ConfigError as exc:
        if HostLayout(config.root).store_path.exists() and runner in roster.read().hosted:
            return _Retiring(name=runner, runner_id=runner, configured=False)
        raise click.ClickException(str(exc)) from exc
    if entry.id is None:
        raise click.ClickException(
            f"runner {entry.name} has no id in {config.config_path}, so the hub holds no runner of it to retire; "
            "remove its [[runner]] by hand"
        )
    return _Retiring(name=entry.name, runner_id=entry.id, configured=any(e.id == entry.id for e in config.runners))
