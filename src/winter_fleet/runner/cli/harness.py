"""``blizzard runner harness`` — operator view of the harness-config bundle."""

from __future__ import annotations

import os

import click

from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.cli.daemon import runner_option
from winter_fleet.runner.cli.directory import load_runner
from winter_fleet.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from winter_fleet.runner.cli.local_command import LocalCommand, launcher
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.environments.factory import WorkspaceLaunch, build_workspace_provider
from winter_fleet.runner.harness.bundle import HarnessBundleNotPublished, require_published
from winter_fleet.runner.harness.wiring import (
    declared,
    inspect_harness_bundle,
    published_harness_snapshot,
    select_harness_bindings,
    shared_inputs,
    version_probe,
)
from winter_fleet.runner.process.child_processes import IChildProcesses


@click.group("harness")
def harness_group() -> None:
    """Operator: the harness-config bundle this runtime loads."""


@harness_group.command("status", cls=LocalCommand, areas=[launcher()], collaborators={"children": IChildProcesses})
@click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
)
@runner_option
def harness_status(directory: str, runner: str | None, children: IChildProcesses) -> None:
    """Report the bundle sources, the published snapshot, and the autonomy setting.

    Prints names and paths only, never file contents. Exits 1 when a bundle is configured
    but no snapshot is published."""
    config = load_runner(directory, runner=runner)
    try:
        click.echo(f"autonomy: {config.autonomy} (from {config.autonomy_source})")
        tracing = TracingSettings.of(os.environ)
        shared = shared_inputs(config.harness_settings(tracing))
        selection = select_harness_bindings(
            config.harness_sections, versions=version_probe(children, config.worker_env(tracing).tool())
        )
        launch = WorkspaceLaunch(children=children, env=config.tool_env(tracing))
        spawn_roots = dict.fromkeys(
            build_workspace_provider(workspace.settings(config.root), launch=launch).spawn_root()
            for workspace in config.bound_workspaces
        )
        for declaration, section in declared(config.harness_sections, selection):
            _echo(
                tuple(
                    dict.fromkeys(
                        line
                        for spawn_root in spawn_roots
                        for line in declaration.diagnostics(section, shared, spawn_root=spawn_root)
                    )
                )
            )
        if config.harness_config_dir is None:
            click.echo("config_dir: none")
            for declaration, section in declared(config.harness_sections, selection):
                _echo(declaration.unbundled_status(section))
            return
        click.echo(f"config_dir: {config.harness_config_dir}")
        sources = inspect_harness_bundle(config.harness_config_dir, selection)
        for source in sources:
            click.echo(f"{source.dirname}: source {source.source_dir}; entry points: {', '.join(source.entry_points)}")
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        snapshot = require_published(config.harness_config_dir, published_harness_snapshot(config.root))
    except HarnessBundleNotPublished as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"snapshot: {snapshot}")
    for declaration, _ in declared(config.harness_sections, selection):
        _echo(declaration.snapshot_status(snapshot, sources))


def _echo(lines: tuple[str, ...]) -> None:
    for line in lines:
        click.echo(line)
