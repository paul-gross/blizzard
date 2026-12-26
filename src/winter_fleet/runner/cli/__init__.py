"""``winter-fleet runner <cmd>``, and its old name ``blizzard runner <cmd>`` — the registry: declares the root
``runner`` group and maps each concept module's commands onto it as ``"<module>:<attribute>"``."""

from __future__ import annotations

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.operator_trace import OperatorGroup
from winter_fleet.foundation.setting_names import RUNNER_SETTINGS
from winter_fleet.runner.cli.worker_call import WorkerSession

_CLI = "winter_fleet.runner.cli"

_COMMANDS = {
    "sentinel-tool": f"{_CLI}.sentinel:sentinel_tool",
    "init": f"{_CLI}.runtime:init",
    "migrate": f"{_CLI}.runtime:migrate_cmd",
    "host": f"{_CLI}.runtime:host",
    "tick": f"{_CLI}.tick:tick_cmd",
    "add": f"{_CLI}.runners:add",
    "retire": f"{_CLI}.runners:retire",
    "ingest": f"{_CLI}.ingest:ingest",
    "workspace": f"{_CLI}.host_records:workspace_group",
    "subscription": f"{_CLI}.host_records:subscription_group",
    "token": f"{_CLI}.token:token_group",
    "store": f"{_CLI}.store:store_group",
    "external-usage": f"{_CLI}.external_usage:external_usage_group",
    "heartbeat": f"{_CLI}.worker:heartbeat",
    "session-end": f"{_CLI}.worker:session_end",
    "ask": f"{_CLI}.worker:ask",
    "attach": f"{_CLI}.worker:attach",
    "work-items": f"{_CLI}.worker:work_items",
    "pm-items": f"{_CLI}.worker:pm_items",
    "chunk": f"{_CLI}.worker:chunk_group",
    "prompt": f"{_CLI}.prompt:prompt_group",
    "settings": f"{_CLI}.settings:settings_group",
    "harness": f"{_CLI}.harness:harness_group",
    "transcript": f"{_CLI}.transcript:transcript_group",
    "artifact": f"{_CLI}.artifact:artifact_group",
    "garden": f"{_CLI}.garden:garden_group",
    "finding": f"{_CLI}.finding:finding_group",
    "scope": f"{_CLI}.scope:scope_group",
    "analytics": f"{_CLI}.analytics:analytics_group",
    "traces": f"{_CLI}.traces:traces_group",
    "status": f"{_CLI}.control:status",
    "pause": f"{_CLI}.control:pause",
    "start": f"{_CLI}.control:start",
    "clear-floor": f"{_CLI}.control:clear_floor",
    "takeover": f"{_CLI}.takeover:takeover",
    "requeue": f"{_CLI}.control:requeue",
    "selftest": f"{_CLI}.control:selftest",
    "opencode": f"{_CLI}.opencode_group:opencode_group",
}


#: The commands that act on this machine's own runner runtime; `winter runner` has no counterpart. A lazy
#: subcommand (``transcript reship``, every ``opencode`` one) is local too, and is never marked.
_LOCAL = frozenset(
    {
        "init",
        "sentinel-tool",
        "migrate",
        "host",
        "ingest",
        "store reset",
        "external-usage probe",
        "harness status",
        "prompt list",
        "prompt get",
        "prompt diff",
        "prompt status",
    }
)


class _RunnerGroup(OperatorGroup):
    """The root of a runner command: it owns the process's :class:`WorkerSession` for the command's run."""

    def invoke(self, ctx: click.Context) -> object:
        return WorkerSession.begin(ctx, CliCollaborators.of(ctx)).run(lambda: super(_RunnerGroup, self).invoke(ctx))


#: The live commands that also write a stopped host's store, which `winter runner` cannot reach.
STOPPED_HOST_COMMANDS = frozenset(
    {"add", "retire", "tick", "token set", "prompt install", "prompt clear"}
    | {
        f"{record} {verb}"
        for record in ("workspace", "subscription")
        for verb in ("list", "get", "create", "edit", "retire", "enable")
    }
)


@click.group(
    cls=_RunnerGroup,
    lazy=_COMMANDS,
    trace_root="runner",
    local=_LOCAL,
    stopped=STOPPED_HOST_COMMANDS,
    renamed={"attach": "artifact create", "pm-items": "work-items"},
    invoke_without_command=True,
    settings=RUNNER_SETTINGS,
)
@click.pass_context
def runner(ctx: click.Context) -> None:
    """Talk to — or become — the Winter Fleet runner."""
    if ctx.invoked_subcommand is None:
        runner.note_former_name(ctx, [])
        host = runner.get_command(ctx, "host")
        assert host is not None
        ctx.invoke(host)


#: The runner root of ``winter-fleet``.
services = runner.services("Run the runner host, or maintain its store and configuration, on this machine.")
