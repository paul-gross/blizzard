"""``runner tick`` with no host serving its directory: one pass of the selected runner on a host of one, opened over
the host's store once the directory is held and the store found current, and closed before the hold is released."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.runtime import click_exception_on
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.cli.daemon import Door
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.recorded_host import recorded_host_of
from winter_fleet.runner.cli.runtime import InitCollaborators, reconcile_host_scratch
from winter_fleet.runner.cli.store_guard import judged_store, resolve_runner, store_held
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.host_config import BuiltRunner, HostConfig, RunnerEntry
from winter_fleet.runner.host_file_runners import HostedEntries, HostFileRunners
from winter_fleet.runner.host_record_seed import HostRecordReads, HostRecordSeed
from winter_fleet.runner.host_records_live import HostRecordsReconcile
from winter_fleet.runner.host_root import open_standalone_runner
from winter_fleet.runner.host_seeding import HostedRunnerSeeder, SeedRefused
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.loop_wiring import tick_once
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.store.runner_bound import RunnerLeaseRecords
from winter_fleet.runner.stores import IRunnerAudit


def tick_stopped_host(ctx: click.Context, directory: str, door: Door, runner: str | None) -> None:
    """Hold the directory and check the store's revision; open the host of one over the host's own keys, its
    workspaces and subscriptions left to the records it seeds; resolve and judge the runner through its roster; seed
    the host as its start would; then open the runner's child and run one pass. Everything opened closes before the
    hold is released, on failure too."""
    config = load_host(directory)
    with store_held(config, action="run a tick", door=door):
        with click_exception_on(ConfigError):
            host = InitCollaborators.of(ctx).open_host_of_one(
                replace(config.host_view(), workspaces=(), subscriptions=()),
                config,
                clock=CliCollaborators.of(ctx).wall_clock,
                host_token=config.host_token.value,
                # A key the host cannot read is refused as the seed seals, behind the runner's own refusals.
                defer_token_keys=True,
            )
        try:
            resolver = host.infrastructure.resolver
            built = _selected(
                config,
                runner,
                _HostOfOne(
                    roster=resolver.get(IReadHostRoster),
                    seed=resolver.get(HostRecordSeed),
                    reads=resolver.get(HostRecordReads),
                    file_runners=resolver.get(HostFileRunners),
                    entries=resolver.get(HostedEntries),
                    seeder=resolver.get(HostedRunnerSeeder),
                    tool_profile=resolver.get(ToolProfileHolder),
                    reconcile=resolver.get(HostRecordsReconcile),
                ),
            )
        except BaseException as failure:
            try:
                host.close()
            except BaseException as cleanup:
                failure.add_note(f"closing the host of one also failed: {cleanup!r}")
            raise
        with click_exception_on(ConfigError):
            opened = open_standalone_runner(
                host, config, built, publish_bundle=True, host_token=config.host_token.value, settings=True
            )
        try:
            (child,) = opened.children
            if snapshot := child.resolver.get(HarnessSets).current.bundle:
                click.echo(snapshot.summary())
            resolver = opened.root.owner.resolver
            reconcile_host_scratch(
                built.config,
                [entry.id for entry in config.runners if entry.id is not None],
                audit=resolver.get(IRunnerAudit),
                lease_records=resolver.get(RunnerLeaseRecords),
            )
            tick_once(child)
        finally:
            opened.close()


@dataclass(frozen=True)
class _HostOfOne:
    """What the tick reads and seeds through on its host of one, before its runner's child opens."""

    roster: IReadHostRoster
    seed: HostRecordSeed
    reads: HostRecordReads
    file_runners: HostFileRunners
    entries: HostedEntries
    seeder: HostedRunnerSeeder
    tool_profile: ToolProfileHolder
    reconcile: HostRecordsReconcile


def _selected(config: HostConfig, runner: str | None, host: _HostOfOne) -> BuiltRunner:
    """The runner ``runner`` names, resolved and judged through the roster, with the host seeded and its holders
    filled for it: its tool profile, the active workspaces and its own subscriptions."""
    with click_exception_on(ConfigError):
        entry = resolve_runner(config, runner, host.roster)
    if entry.id is None:
        raise click.ClickException(f"runner {entry.name} is not built, so a tick cannot drive it")
    judged_store(config, host.roster, refuse_foreign=True)
    built = _seeded(config, entry, host)
    # The host's own profile is its [tools]; the pass runs the runner's tools under the runner's profile.
    host.tool_profile.hold(built.config.tool_env(TracingSettings.of(os.environ)))
    with click_exception_on(ConfigError):
        host.reconcile.fill(built.config.workspaces, built.config.subscriptions)
    return built


def _seeded(config: HostConfig, entry: RunnerEntry, host: _HostOfOne) -> BuiltRunner:
    """Seed the host as its start would — its records, its file's runners, then each runner it hosts — and the
    selected ``entry``'s runner as seeded. Refused while any runner is halted, or when the entry's runner is
    retired."""
    host.seed.seed()
    recorded_host_of(host.reads)
    host.file_runners.host(click.echo)
    try:
        projections = host.seeder.seed(host.entries.active(), click.echo)
    except SeedRefused as exc:
        raise click.ClickException(exc.message) from exc
    halted = [item for item in projections if isinstance(item, HaltedRunner)]
    halted += [item for item in config.projections() if isinstance(item, HaltedRunner) and item.id is None]
    if halted:
        raise click.ClickException("\n".join(item.describe() for item in halted))
    built = next((item for item in projections if isinstance(item, BuiltRunner) and item.id == entry.id), None)
    if built is None:
        raise click.ClickException(f"runner {entry.name} ({entry.id}) is retired, so a tick cannot drive it")
    return built
