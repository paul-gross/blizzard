"""The root span an operator's ``blizzard hub`` / ``blizzard runner`` command records.

The operator counterpart of ``WorkerSession``: with an OTLP endpoint configured and no worker identity,
the command is one span, its ``traceparent`` rides its requests, and it is posted as the command ends.
Nothing of the emitter loads until a span exists. Contract:
``blizzard-product:/delivered/tracing/platform-spans/spec/instrumentation.md``."""

from __future__ import annotations

import copy
import os
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

import click

from winter_fleet.cli.collaborators import CliCollaborators
from winter_fleet.cli.lazy_group import LazyGroup
from winter_fleet.foundation import logging
from winter_fleet.foundation.setting_names import (
    HUB_TRACE_DEBUG,
    RUNNER_TRACE_DEBUG,
    RoleSettings,
    SettingConflict,
    refuse_conflicts,
)
from winter_fleet.foundation.trace_export.settings import configured_endpoint, export_switched_off
from winter_fleet.foundation.worker_identity import TRACEPARENT, WORKER_URL

if TYPE_CHECKING:
    from winter_fleet.foundation.cli_spans import CliSpan
    from winter_fleet.foundation.otlp_destination import OtlpDestination

# A worker's spawn environment, under either spelling: it traces through its runner, never to an operator's endpoint.
_WORKER_MARKERS = (*TRACEPARENT.spellings, *WORKER_URL.spellings)
SERVICE_DEFAULT = "blizzard-cli"
TRACEPARENT_HEADER = "traceparent"

# Commands never wrapped in an operator span: `host` traces as a daemon.
_NEVER_TRACED = frozenset({"host"})
_META_KEY = "winter_fleet.cli.operator_trace"
_RUNNING_META_KEY = "winter_fleet.cli.running_host_command"

#: The old names of ``winter-fleet``, each still a console script of its own.
_FORMER_PROGRAMS = frozenset({"blizzard", "blizzard-hub", "blizzard-runner"})


def exit_code_of(exc: BaseException) -> int:
    """The process exit code a command's exception ends in, as click's ``main`` would turn it."""
    if isinstance(exc, (click.exceptions.Exit, click.ClickException)):
        return exc.exit_code
    if isinstance(exc, SystemExit):
        return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return 1


class ITraceHeaders(Protocol):
    """Where a request's trace headers come from: the running command's trace, or nothing."""

    def headers(self) -> dict[str, str]: ...


class _Untraced:
    """The header source of a command no operator group ran — it carries none."""

    def headers(self) -> dict[str, str]:
        return {}


UNTRACED: ITraceHeaders = _Untraced()


class OperatorTrace:
    """One operator command's state: the destination it will post to, and its root span once the
    command's own name is known."""

    def __init__(self, root: str, collaborators: CliCollaborators, environ: Mapping[str, str] | None = None) -> None:
        self._root = root
        self._collaborators = collaborators
        self._environ = os.environ if environ is None else environ
        self._destination = self._resolve_destination()
        self._span: CliSpan | None = None

    @classmethod
    def begin(cls, ctx: click.Context, root: str, collaborators: CliCollaborators) -> OperatorTrace:
        trace = cls(root, collaborators)
        ctx.find_root().meta[_META_KEY] = trace
        return trace

    @classmethod
    def of(cls, ctx: click.Context) -> OperatorTrace | None:
        return ctx.find_root().meta.get(_META_KEY)

    @classmethod
    def source(cls, ctx: click.Context) -> ITraceHeaders:
        """The header source of the command ``ctx`` belongs to — :data:`UNTRACED` when no operator group ran."""
        return cls.of(ctx) or UNTRACED

    def headers(self) -> dict[str, str]:
        """The ``traceparent`` a request of this command carries — empty until its span opens."""
        if self._span is None:
            return {}
        return {TRACEPARENT_HEADER: self._span.traceparent}

    def _resolve_destination(self) -> OtlpDestination | None:
        """The endpoint to post to, only when this is an operator: not a worker's environment, and
        an endpoint configured and not switched off. The cheap checks come first so an untraced
        command never imports the resolver."""
        if any(self._environ.get(name) for name in _WORKER_MARKERS):
            return None
        if not configured_endpoint(self._environ) or export_switched_off(self._environ):
            return None
        from winter_fleet.foundation.otlp_destination import OtlpDestination

        return OtlpDestination.of(self._environ)

    def command_resolved(self, group: click.Group, ctx: click.Context, args: list[str]) -> None:
        """Open the root span once the command is known — before its body runs — unless it is one
        that is never traced."""
        if self._destination is None or self._span is not None:
            return
        names, _ = named_command(group, ctx, args)
        if not names:
            return
        if names[0] in _NEVER_TRACED:
            self._destination = None
            return
        from winter_fleet.foundation import cli_spans

        self._span = cli_spans.CliSpan.root(
            " ".join([self._root, *names]), service_name=_service_name(self._environ), clock=self._collaborators.clock
        )

    def run(self, invoke: Callable[[], object]) -> object:
        """Run a command, then finish the trace with the exit code it ends in."""
        code = 0
        try:
            return invoke()
        except BaseException as exc:
            code = exit_code_of(exc)
            raise
        finally:
            self.finish(code)

    def finish(self, exit_code: int) -> None:
        """Send the span if one opened, then close the client that carried it."""
        span, destination = self._span, self._destination
        self._span = None
        if span is None or destination is None:
            return
        from winter_fleet.foundation import cli_spans

        span.finish(exit_code)
        client = self._collaborators.client_factory()
        if cli_spans.send(
            client,
            destination.url,
            span,
            headers=destination.headers,
            cap=cli_spans.OPERATOR_SEND_CAP_SECONDS,
            environ=self._environ,
            debug=HUB_TRACE_DEBUG if self._root == "hub" else RUNNER_TRACE_DEBUG,
        ):
            client.close()


def named_command(group: click.Group, ctx: click.Context, args: list[str]) -> tuple[list[str], click.Command]:
    """The command ``args`` name under ``group``, and the names down to it — only names that resolve, never an option
    or a value."""
    names: list[str] = []
    current: click.Command = group
    for arg in args:
        if not isinstance(current, click.Group) or arg.startswith("-"):
            break
        command = current.get_command(ctx, arg)
        if command is None:
            break
        names.append(command.name or arg)
        current = command
    return names, current


def running_host_command(ctx: click.Context) -> str | None:
    """The ``winter`` command to use instead while the host runs, when ``ctx`` is a ``winter-fleet`` command that works
    only on a stopped one; ``None`` otherwise."""
    return ctx.find_root().meta.get(_RUNNING_META_KEY)


def _service_name(environ: Mapping[str, str]) -> str:
    from winter_fleet.foundation.trace_attributes import service_name

    return service_name(environ, SERVICE_DEFAULT)


class OperatorGroup(LazyGroup):
    """A lazy command registry whose commands are operator-traced: the root of ``hub`` or ``runner``.

    The trace finishes — and the span is sent — as the command ends, before click reports any error.

    Every leaf but the ``local`` ones, named by their path under this root, is a live client the native
    ``winter <root>`` replaces, so each is marked deprecated in its favour as it loads. ``renamed`` maps an old
    spelling to the path that took its place, which its mark names. A ``stopped`` one also works on a daemon that is
    not running, where the native client cannot, so its mark holds only while the daemon runs. ``settings`` are what the
    root's process reads under two names; a pair that disagrees refuses the command, and its log format is selected.

    :meth:`services` is the same root as ``winter-fleet`` carries it."""

    def __init__(
        self,
        *args: Any,
        trace_root: str,
        local: frozenset[str],
        renamed: Mapping[str, str] | None = None,
        stopped: frozenset[str] = frozenset(),
        settings: RoleSettings | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._settings = settings
        self._trace_root = trace_root
        self._local = local
        self._renamed = renamed or {}
        self._stopped = stopped
        self._full: OperatorGroup | None = None

    def services(self, summary: str) -> OperatorGroup:
        """This root with only the ``local`` and ``stopped`` commands, none of them deprecated: what runs and maintains
        the service on this machine. Any other command is refused by naming its ``winter`` replacement, and so is a
        ``stopped`` one that finds the host running."""
        services = copy.copy(self)
        services.help = summary
        services._full = self
        return services

    def list_commands(self, ctx: click.Context) -> list[str]:
        names = super().list_commands(ctx)
        return names if self._full is None else [name for name in names if self.get_command(ctx, name) is not None]

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        command = super().get_command(ctx, cmd_name)
        if command is None:
            return None
        if self._full is not None:
            return self._kept(ctx, command, cmd_name)
        self._deprecate(command, cmd_name)
        return command

    def _kept(self, ctx: click.Context, command: click.Command, path: str) -> click.Command | None:
        """``command`` as ``winter-fleet`` carries it, or ``None`` when it carries nothing of it."""
        kept = copy.copy(command)
        if path in self._local or path in self._stopped:
            kept.deprecated = False
            return kept
        if not isinstance(kept, click.Group):
            return None
        children = {name: self._kept(ctx, child, f"{path} {name}") for name, child in kept.commands.items()}
        kept.commands = {name: child for name, child in children.items() if child is not None}
        return kept if kept.list_commands(ctx) else None

    def _deprecate(self, command: click.Command, path: str) -> None:
        if path in self._local:
            return
        if isinstance(command, click.Group):
            for name, child in command.commands.items():
                self._deprecate(child, f"{path} {name}")
            return
        use = f"Use `{self._replacement(path)}`"
        if path in self._stopped:
            use += f" while the host runs, and `winter-fleet {self._trace_root} {path}` while it is stopped"
        command.deprecated = f"{use}."

    def _replacement(self, path: str) -> str:
        return f"winter {self._trace_root} {self._renamed.get(path, path)}"

    def _admit(self, ctx: click.Context, args: list[str]) -> None:
        """Refuse a command ``winter-fleet`` does not carry, and note what replaces one it carries for a stopped
        host."""
        if self._full is None:
            return
        names, _ = named_command(self._full, ctx, args)
        carried, _ = named_command(self, ctx, args)
        path = " ".join(names)
        if names != carried:
            raise click.UsageError(
                f"`{ctx.command_path} {path}` is not a command: it talks to a running {self._trace_root}. "
                f"Use `{self._replacement(path)}`."
            )
        if path in self._stopped:
            ctx.find_root().meta[_RUNNING_META_KEY] = self._replacement(path)

    def note_former_name(self, ctx: click.Context, args: list[str]) -> None:
        """One line on stderr when a command ``winter-fleet`` carries was run under an old program name. A command
        marked deprecated prints its own line instead."""
        if ctx.find_root().info_name not in _FORMER_PROGRAMS:
            return
        names, command = named_command(self, ctx, args)
        if command.deprecated or (isinstance(command, click.Group) and names):
            return
        old, new = (" ".join([start, *names]) for start in (ctx.command_path, f"winter-fleet {self._trace_root}"))
        click.echo(f"`{old}` is deprecated. Use `{new}`.", err=True)

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # Before the command traces, opens a store or sends a request.
        if self._settings is not None:
            try:
                refuse_conflicts(self._settings)
            except SettingConflict as conflict:
                raise click.ClickException(str(conflict)) from conflict
            logging.select(self._settings.log_format)
        return super().parse_args(ctx, args)

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        self._admit(ctx, args)
        self.note_former_name(ctx, args)
        trace = OperatorTrace.of(ctx)
        if trace is not None:
            trace.command_resolved(self, ctx, args)
        return super().resolve_command(ctx, args)

    def invoke(self, ctx: click.Context) -> object:
        trace = OperatorTrace.begin(ctx, self._trace_root, CliCollaborators.of(ctx))
        return trace.run(lambda: super(OperatorGroup, self).invoke(ctx))
