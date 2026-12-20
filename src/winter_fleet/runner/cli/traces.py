"""``blizzard runner traces`` — operator verbs over the runner's lease-trace export; pure clients of the local API."""

from __future__ import annotations

import json
from datetime import datetime

import click
from pydantic import TypeAdapter

from winter_fleet.cli.collaborators import HTTPError
from winter_fleet.cli.window import refuse_bad_window, replay_windows, resume_since, since_option, until_option
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.runner.cli.daemon import DaemonDoor
from winter_fleet.runner.cli.daemon_command import ContainerDaemonCommand
from winter_fleet.wire.runner_traces import (
    HarnessTelemetryStatus,
    RunnerTraceReplayFailure,
    RunnerTraceReplayResponse,
    RunnerTraceStatusResponse,
)
from winter_fleet.wire.traces import TRACE_REPLAY_FAILED, TRACE_REPLAY_UNAVAILABLE, TRACE_REPLAY_WINDOW_REFUSED

#: A replay runs inside the request, and a week-long window outlasts the default local-client timeout.
_REPLAY_TIMEOUT = 600.0
#: The replay refusals named by their reason; any other is shown in the runner's own words.
_REPLAY_REFUSALS = {TRACE_REPLAY_UNAVAILABLE: "replay unavailable", TRACE_REPLAY_WINDOW_REFUSED: "window refused"}

_COLLECTOR_HINT = "point the runner at an OpenTelemetry Collector that receives OTLP over HTTP, and fan out from there"


_OUTCOME_TEXT = {
    "captured": "captured",
    "operator_configured": "operator-configured (not captured)",
    "no_runner_destination": "no runner destination (not captured)",
    "off": "off",
}
_SIGNAL_UNIT = {"traces": "spans", "metrics": "data points", "logs": "log records"}


def harness_telemetry_lines(harness: HarnessTelemetryStatus | None) -> list[str]:
    """The ``harness telemetry`` section: one line per signal, its outcome and, where captured, what the
    runner's receiver has taken in; a single ``off`` line where every signal is off. Empty where the runner
    reported no plan."""
    if harness is None:
        return []
    if all(getattr(harness, signal).outcome == "off" for signal in _SIGNAL_UNIT):
        return ["harness telemetry: off"]
    lines = ["harness telemetry:"]
    for signal, unit in _SIGNAL_UNIT.items():
        entry = getattr(harness, signal)
        line = f"  {signal}: {_OUTCOME_TEXT.get(str(entry.outcome), str(entry.outcome))}"
        if entry.outcome == "captured":
            line += f"  ({entry.accepted} {unit} accepted, {entry.dropped} dropped)"
        lines.append(line)
    return lines


def _status_lines(s: RunnerTraceStatusResponse) -> list[str]:
    if s.state == "enabled":
        lines = [f"tracing: on, exporting to {s.endpoint}"]
    elif s.state == "rejected":
        return [
            f"tracing: off — {s.rejected_setting}={s.rejected_value!r} is not supported",
            _COLLECTOR_HINT,
            *harness_telemetry_lines(s.harness_telemetry),
        ]
    else:
        return ["tracing: off", *harness_telemetry_lines(s.harness_telemetry)]
    cursor = s.cursor_at or "none yet"
    lag = "none waiting" if s.lag_seconds is None else f"{s.lag_seconds:.0f}s"
    lines.append(f"cursor: {cursor}  lag: {lag}")
    if s.last_export_at is None:
        lines.append("last export: none")
    else:
        lines.append(f"last export: {s.last_export_at}  ({s.last_export_span_count} spans)")
    if s.last_error_at is None:
        lines.append("last error: none")
    else:
        ongoing = "ongoing" if s.last_error_ongoing else "recovered"
        lines.append(f"last error: {s.last_error_at}  ({ongoing})  {s.last_error_message}")
    receiver = s.receiver
    if receiver is not None:
        lines.append(f"worker spans: {receiver.accepted_spans} accepted, {receiver.dropped_spans} dropped")
    return [*lines, *harness_telemetry_lines(s.harness_telemetry)]


@click.group("traces")
def traces_group() -> None:
    """Operator verbs over the runner's lease-trace export."""


@traces_group.command("status", cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor})
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the response body as JSON.")
def traces_status(as_json: bool, directory: str, runner_url: str | None, runner: str | None, door: DaemonDoor) -> None:
    """Whether tracing is on, the endpoint's origin, the cursor and its lag, the last export, and the
    last error. A credential in the endpoint is never shown."""
    with door("traces status") as daemon:
        raw, status = daemon.decode_answer(
            daemon.get("/api/traces/status"),
            TypeAdapter(RunnerTraceStatusResponse),
        )
    if as_json:
        click.echo(json.dumps(raw, indent=2))
        return
    for line in _status_lines(status):
        click.echo(line)


@traces_group.command("replay", cls=ContainerDaemonCommand, collaborators={"door": DaemonDoor, "wall_clock": IClock})
@since_option(required=True)
@until_option(required=True)
@click.option("--dry-run", is_flag=True, default=False, help="Count what would be told; export nothing.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Print the response body as JSON.")
def traces_replay(
    since: datetime,
    until: datetime,
    dry_run: bool,
    as_json: bool,
    directory: str,
    runner_url: str | None,
    runner: str | None,
    door: DaemonDoor,
    wall_clock: IClock,
) -> None:
    """Export again the spans of every node-step run that ended in [since, until), under their original span
    ids, so a span the trace backend already holds is not duplicated; ongoing export is unaffected. A range
    over replay_max_window is sent in windows; a failure names the --since to resume from."""
    refuse_bad_window(since, until, wall_clock)
    total = {"leases": 0, "spans": 0, "batches": 0, "windows": 0}
    progress: list[str] = []
    with door("traces replay") as daemon:
        _, status = daemon.decode_answer(
            daemon.get("/api/traces/status"),
            TypeAdapter(RunnerTraceStatusResponse),
        )
        windows = replay_windows(since, until, status.replay_max_window_seconds)
        for number, (start, stop) in enumerate(windows, 1):
            body = {"since": iso_utc(start), "until": iso_utc(stop), "dry_run": dry_run}
            where = f"window {number} of {len(windows)}; resume with --since {resume_since(start)}"
            try:
                resp = daemon.client.post(daemon.runner_path("/api/traces/replay"), json=body, timeout=_REPLAY_TIMEOUT)
            except HTTPError as exc:
                raise click.ClickException(f"{daemon.unreachable(exc).message} ({where})") from exc
            reading = daemon.refusal(resp)
            if reading is not None and reading.type == TRACE_REPLAY_FAILED:
                try:
                    _, failure = daemon.decode_answer(resp, TypeAdapter(RunnerTraceReplayFailure))
                except click.ClickException as exc:
                    raise click.ClickException(f"{exc.message} ({where})") from None
                raise click.ClickException(
                    f"{failure.detail} (told {failure.leases} leases, {failure.spans} spans "
                    f"in {failure.batches} batches before it stopped; {where})"
                )
            if reading is not None:
                reason = _REPLAY_REFUSALS.get(reading.type or "")
                if reason is not None:
                    raise click.ClickException(f"{reason}: {reading.message} ({where})")
                raise click.ClickException(f"{daemon.refused(resp, reading).message} ({where})")
            try:
                _, result = daemon.decode_answer(resp, TypeAdapter(RunnerTraceReplayResponse))
            except click.ClickException as exc:
                raise click.ClickException(f"{exc.message} ({where})") from None
            for key in ("leases", "spans", "batches"):
                total[key] += getattr(result, key)
            total["windows"] = number
            if len(windows) > 1 and not as_json:
                progress.append(
                    f"window {number} of {len(windows)} [{iso_utc(start)}, {iso_utc(stop)}): "
                    f"{result.leases} leases, {result.spans} spans"
                )
    for line in progress:
        click.echo(line, err=True)
    if as_json:
        click.echo(json.dumps({**total, "dry_run": dry_run}, indent=2))
        return
    verb = "would tell" if dry_run else "told"
    click.echo(f"{verb} {total['leases']} leases, {total['spans']} spans in {total['batches']} batches")
