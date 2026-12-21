"""``winter-fleet hub <cmd>``, and its old name ``blizzard hub <cmd>`` — the registry: declares the root ``hub`` group
and maps each concept module's commands onto it as ``"<module>:<attribute>"``, imported only when a command
runs, so a client verb never loads the OpenTelemetry SDK or the hub's daemon stack."""

from __future__ import annotations

import click

from winter_fleet.cli.operator_trace import OperatorGroup
from winter_fleet.foundation.operator_sessions.internal.session_file import SessionFile
from winter_fleet.foundation.setting_names import HUB_SETTINGS
from winter_fleet.hub.cli.collaborators import HubCliCollaborators
from winter_fleet.hub.cli.session_service import SessionService

_CLI = "winter_fleet.hub.cli"

_COMMANDS = {
    "init": f"{_CLI}.runtime:init",
    "migrate": f"{_CLI}.runtime:migrate_cmd",
    "host": f"{_CLI}.runtime:host",
    "status": f"{_CLI}.status:status",
    "rotate-signing-key": f"{_CLI}.auth:rotate_signing_key",
    "login": f"{_CLI}.auth:login",
    "logout": f"{_CLI}.auth:logout",
    "chunk": f"{_CLI}.chunk:chunk_group",
    "item": f"{_CLI}.item:item_group",
    "flow": f"{_CLI}.flow:flow_group",
    "runner": f"{_CLI}.runner:runner_group",
    "runner-host": f"{_CLI}.runner_host:runner_host_group",
    "graph": f"{_CLI}.graph:graph_group",
    "scope": f"{_CLI}.scope:scope_group",
    "secret": f"{_CLI}.secret:secret_group",
    "source": f"{_CLI}.source:source_group",
    "repo": f"{_CLI}.repo:repo_group",
    "forge": f"{_CLI}.forge:forge_group",
    "credential": f"{_CLI}.credential:credential_group",
    "project": f"{_CLI}.project:project_group",
    "config": f"{_CLI}.config:config_group",
    "urgency": f"{_CLI}.urgency:urgency_group",
    "settings": f"{_CLI}.settings:settings_group",
    "routine": f"{_CLI}.routine:routine_group",
    "cadence": f"{_CLI}.cadence:cadence_group",
    "run": f"{_CLI}.garden_run:run_group",
    "finding": f"{_CLI}.finding:finding_group",
    "garden-proposal": f"{_CLI}.garden_proposal:garden_proposal_group",
    "queue": f"{_CLI}.queue:queue_group",
    "backlog": f"{_CLI}.backlog:backlog_group",
    "decision": f"{_CLI}.decision:decision_group",
    "question": f"{_CLI}.question:question_group",
    "analytics": f"{_CLI}.analytics:analytics_group",
    "events": f"{_CLI}.events:events",
    "traces": f"{_CLI}.traces:traces_group",
    "egress": f"{_CLI}.egress:egress_group",
    "tenant": f"{_CLI}.tenant:tenant_group",
    "member": f"{_CLI}.member:member_group",
    "invite": f"{_CLI}.invite:invite_group",
    "admin": f"{_CLI}.admin:admin_group",
}


#: The commands that act on this machine's own hub runtime; `winter hub` has no counterpart.
_LOCAL = frozenset(
    {"init", "migrate", "host", "config check", "config check-forges", "config import-legacy", "secret rotate-key"}
)


@click.group(
    cls=OperatorGroup,
    lazy=_COMMANDS,
    trace_root="hub",
    local=_LOCAL,
    renamed={"chunk pm": "chunk work-items"},
    invoke_without_command=True,
    settings=HUB_SETTINGS,
)
@click.pass_context
def hub(ctx: click.Context) -> None:
    """Talk to — or become — the Winter Fleet hub."""
    # One session service every subcommand inherits, through the carrier pinned here; who may write through it is
    # pinned by
    # tests/guards/test_layering.py::test_iwritesessionstore_is_named_only_inside_sessions_or_the_composition_root.
    HubCliCollaborators.resolve(ctx, lambda: SessionService(SessionFile.of()))
    if ctx.invoked_subcommand is None:
        hub.note_former_name(ctx, [])
        host = hub.get_command(ctx, "host")
        assert host is not None
        ctx.invoke(host)


#: The hub root of ``winter-fleet``.
services = hub.services("Run the hub, or maintain its store and configuration, on this machine.")
