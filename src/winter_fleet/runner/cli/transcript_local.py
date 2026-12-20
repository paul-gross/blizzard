"""``winter-fleet runner transcript reship`` and ``backfill``: operator verbs that write a stopped host's transcript
lane."""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.runtime import click_exception_on
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.cli.children import command_versions
from winter_fleet.runner.cli.daemon import Door, runner_option
from winter_fleet.runner.cli.directory import load_host
from winter_fleet.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.cli.store_guard import judged_store, resolve_runner, store_held
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.harness.bundle import BundleSnapshot
from winter_fleet.runner.harness.wiring import load_published_harness_bundle, select_harness_bindings
from winter_fleet.runner.host_config import BuiltRunner, HostConfig, HostConfigError
from winter_fleet.runner.host_root import open_standalone_runner
from winter_fleet.runner.hosting.roster import IReadHostRoster
from winter_fleet.runner.loop_wiring import backfill_transcripts, reship_transcript
from winter_fleet.runner.transcripts.backfill import TranscriptReshipError


@contextmanager
def _transcript_runner(
    ctx: click.Context, directory: str, *, runner: str | None, verb: str, action: str
) -> Generator[OwnedChild]:
    """Every store-writing transcript verb's guards, shared so a second verb cannot ship with fewer of them than the
    first, and the selected runner's child the verb drives, on a host of one of the verb's own.

    The directory is held and the store found current before the host of one opens; the runner is resolved through its
    roster and judged, and the store refused when foreign, before the runner's child opens beneath it. Everything opened
    closes before the hold is released, on failure too."""
    host = load_host(directory)
    with store_held(host, action=action, door=Door.of(ctx)):
        with click_exception_on(ConfigError):
            opened_host = InitCollaborators.of(ctx).open_host_of_one(
                host.host_view(), host, clock=CliCollaborators.of(ctx).wall_clock
            )
        try:
            built = _selected(host, runner, opened_host.infrastructure.resolver.get(IReadHostRoster), verb=verb)
            bundle = _published_bundle(ctx, built.config)
        except BaseException as failure:
            try:
                opened_host.close()
            except BaseException as cleanup:
                failure.add_note(f"closing the host of one also failed: {cleanup!r}")
            raise
        opened = open_standalone_runner(opened_host, host, built, bundle=bundle)
        try:
            (child,) = opened.children
            yield child
        finally:
            opened.close()


def _selected(host: HostConfig, runner: str | None, roster: IReadHostRoster, *, verb: str) -> BuiltRunner:
    """The runner ``runner`` names, resolved through ``roster``, refused unless it is sound, joined and shipping its
    transcripts, and the store refused when it is foreign."""
    with click_exception_on(ConfigError):
        entry = resolve_runner(host, runner, roster)
        if (errors := host.runner_problems(entry)) or entry.own is None:
            raise HostConfigError(tuple(f"runner {entry.name}: {error}" for error in errors))
    config = host.config_for_runner(entry, entry.own, "")
    if config.runner_id is None:
        raise click.ClickException(
            f"runner {config.name} has not joined its hub and has no id, so it has no transcript lane to touch; "
            "run `winter-fleet runner init` first"
        )
    if not config.transcripts_ship:
        raise click.ClickException(f"[transcripts] ship is false — enable the lane before {verb} into it")
    judged_store(host, roster, refuse_foreign=True)
    return BuiltRunner(config.runner_id, config, entry=entry)


def _published_bundle(ctx: click.Context, config: RunnerConfig) -> BundleSnapshot | None:
    """The bundle for a verb that composes the bindings without serving: a configured bundle is the snapshot already
    published (never published from here, which would move ``current`` under a live daemon), refused when none is."""
    bundle: BundleSnapshot | None = None
    if config.harness_config_dir is not None:
        tracing = TracingSettings.of(os.environ)
        selection = select_harness_bindings(
            config.harness_sections, versions=command_versions(ctx, config.worker_env(tracing).tool())
        )
        try:
            bundle = load_published_harness_bundle(config.harness_config_dir, config.root, selection=selection)
        except ConfigError as exc:
            raise click.ClickException(str(exc)) from exc
    return bundle


@click.command("reship")
@click.argument("segment_id")
@click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
)
@runner_option
@click.pass_context
def transcript_reship(ctx: click.Context, segment_id: str, directory: str, runner: str | None) -> None:
    """Re-read SEGMENT_ID's session and ship it again under a new segment id.

    For a segment the hub holds in a form this runner has outgrown — most often one an older,
    smaller per-record cap shrank. The hub never overwrites an accepted record, so superseding
    one means a second segment: BOTH then show on the board. Same operating rules as `backfill`."""
    try:
        with _transcript_runner(
            ctx, directory, runner=runner, verb="reshipping", action="reship a transcript"
        ) as child:
            report = reship_transcript(child, segment_id)
    except TranscriptReshipError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"reshipped {report.source_segment_id} -> {report.segment_id} "
        f"({report.turns} turns, {report.shipped_bytes} bytes, session {report.session_id})"
    )
    if report.shipping_stopped_reason:
        # Reads as a clean run otherwise: a stopped segment counts as caught up, so `complete`
        # is true and the counts are zero because nothing shipped, not because nothing existed.
        click.echo(
            f"warning: shipping is stopped for this chunk ({report.shipping_stopped_reason}) — "
            "the re-ship sent NOTHING; a re-ship spends the per-chunk budget a second time",
            err=True,
        )
    if not report.complete:
        click.echo(
            "warning: the source was not read to its end — the new segment stays open; "
            "rerun this verb to resume that same segment",
            err=True,
        )
    if report.truncated_reason:
        click.echo(
            f"warning: the new segment is itself marked truncated ({report.truncated_reason}) — "
            "see the event log for what that reason means",
            err=True,
        )


@click.command("backfill")
@click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Runner runtime directory (overrides $BZ_RUNNER_DIR).",
)
@click.option("--dry-run", is_flag=True, help="Report what would import; open, drain and ship nothing.")
@click.option("--limit", type=int, default=None, help="Import at most this many sessions; defer the rest.")
@runner_option
@click.pass_context
def transcript_backfill(
    ctx: click.Context, directory: str, dry_run: bool, limit: int | None, runner: str | None
) -> None:
    """Import the transcripts of sessions this runner ran before it shipped transcripts, best-effort.

    Rerunnable: an already-imported session is skipped, and one left unfinished resumes. Run it as the
    runner's own user with its environment; refused while the host is running."""
    if limit is not None and limit < 1:
        raise click.UsageError("--limit must be at least 1")
    with _transcript_runner(ctx, directory, runner=runner, verb="backfilling", action="backfill transcripts") as child:
        report = backfill_transcripts(child, dry_run=dry_run, limit=limit)
    prefix = "would import" if dry_run else "imported"
    click.echo(f"{prefix} {report.imported}, already present {report.already_present}, gone {report.gone}")
    if report.deferred:
        click.echo(f"note: {report.deferred} session(s) deferred — rerun to pick them up")
    if report.capped:
        click.echo(
            f"warning: {report.capped} imported session(s) lost content to a cap — "
            "the hub refused it or the chunk budget is spent; see the event log",
            err=True,
        )
