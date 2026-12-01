"""``blizzard runner workspace`` / ``subscription`` — the host's workspace and subscription records: create, list,
get, edit, retire and enable. A running host is asked through its routes; a stopped host's store is written directly,
holding the host's directory. Neither writes the host file."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import click
from pydantic import BaseModel, TypeAdapter, ValidationError

from blizzard.cli.collaborators import Response
from blizzard.cli.get_group import GetGroup
from blizzard.cli.refusal import refusal_of
from blizzard.foundation.host_record_kind import RecordKind
from blizzard.foundation.roles import collaborator
from blizzard.runner.cli.daemon import Door, RunnerDaemon, host_answers
from blizzard.runner.cli.directory import load_host
from blizzard.runner.cli.env import DEFAULT_DIR, ENV_RUNNER_DIR
from blizzard.runner.config_table import ConfigError, decode_host_text
from blizzard.runner.host_config import HostConfig
from blizzard.runner.host_records.model import HostRecord, key_name
from blizzard.wire.runner_host import (
    HostSubscriptionCreateRequest,
    HostSubscriptionListResponse,
    HostSubscriptionPatchRequest,
    HostSubscriptionView,
    HostWorkspaceCreateRequest,
    HostWorkspaceListResponse,
    HostWorkspacePatchRequest,
    HostWorkspaceView,
)

if TYPE_CHECKING:
    from blizzard.runner.cli.host_records_stopped import RecordAct

_DIR_OPTION = click.option(
    "--dir",
    "directory",
    default=DEFAULT_DIR,
    envvar=ENV_RUNNER_DIR,
    help="Host directory (overrides $BZ_RUNNER_DIR).",
)


@collaborator
@dataclass(frozen=True)
class _Kind:
    """One record kind's CLI surface: its routes, its write and answer models and its words."""

    kind: RecordKind
    path: str
    create: type[HostWorkspaceCreateRequest] | type[HostSubscriptionCreateRequest]
    patch: type[HostWorkspacePatchRequest] | type[HostSubscriptionPatchRequest]
    view: TypeAdapter[HostWorkspaceView | HostSubscriptionView]
    listing: TypeAdapter[HostWorkspaceListResponse | HostSubscriptionListResponse]

    def route(self, key: str | None = None, verb: str | None = None) -> str:
        path = self.path if key is None else f"{self.path}/{quote(key, safe='')}"
        return path if verb is None else f"{path}/{verb}"


WORKSPACE = _Kind(
    RecordKind.WORKSPACE,
    "/api/host/workspaces",
    HostWorkspaceCreateRequest,
    HostWorkspacePatchRequest,
    TypeAdapter(HostWorkspaceView),
    TypeAdapter(HostWorkspaceListResponse),
)
_SUBSCRIPTION = _Kind(
    RecordKind.SUBSCRIPTION,
    "/api/host/subscriptions",
    HostSubscriptionCreateRequest,
    HostSubscriptionPatchRequest,
    TypeAdapter(HostSubscriptionView),
    TypeAdapter(HostSubscriptionListResponse),
)


def _settings(pairs: tuple[str, ...]) -> dict[str, object]:
    """Each ``KEY=VALUE`` of ``pairs``, its ``VALUE`` a TOML literal."""
    settings: dict[str, object] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise click.BadParameter(f"{pair!r} is not KEY=VALUE", param_hint="KEY=VALUE")
        try:
            parsed = decode_host_text(f"value = {value}", what=key.strip())["value"]
            json.dumps(parsed, allow_nan=False)
        except (ConfigError, ValueError, TypeError) as error:
            raise click.BadParameter(str(error), param_hint="KEY=VALUE") from error
        settings[key.strip()] = parsed
    return settings


def _validated(model: type[BaseModel], body: Mapping[str, object]) -> Any:
    """``body`` as ``model`` takes it, refusing what the route would."""
    try:
        return model.model_validate(dict(body))
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in error.errors())
        raise click.BadParameter(problems, param_hint="KEY=VALUE") from error


def _echo(value: object) -> None:
    click.echo(json.dumps(value, indent=2, ensure_ascii=False))


def _refused(response: Response) -> str:
    """The host's refusal, in words: its message, each failing setting, and its type."""
    refusal = refusal_of(response)
    message = refusal.message or "no reason given"
    errors = refusal.members.get("errors")
    if errors:
        message += f": {json.dumps(errors)}"
    return f"{message} ({refusal.type})" if refusal.type else message


def read_answer[T](daemon: RunnerDaemon, response: Response, adapter: TypeAdapter[T], what: str) -> tuple[Any, T]:
    """``(raw body, value)``: the body as the host sent it, which a verb echoes, and the value decoded against the
    route's served model, which a verb reads. A refusal says the host did not ``what``."""
    if not response.is_success:
        raise click.ClickException(f"the running host at {daemon.where} did not {what}: {_refused(response)}")
    return daemon.decode_answer(response, adapter)


def _read_revision(daemon: RunnerDaemon, view: HostWorkspaceView | HostSubscriptionView, what: str) -> int:
    """The revision of a record read before a write, which a write is conditional on and reported against."""
    if view.revision is None:
        raise click.ClickException(
            f"the running host at {daemon.where} named no revision for the record, so nothing was sent to {what}"
        )
    return view.revision


def _written_revision(daemon: RunnerDaemon, view: HostWorkspaceView | HostSubscriptionView, what: str) -> int:
    """The revision a write the host accepted answers with."""
    if view.revision is None:
        raise click.ClickException(
            f"the running host at {daemon.where} accepted the request to {what} but named no revision for the record"
        )
    return view.revision


class _Host:
    """The host a verb acts on: running, reached over its socket, or stopped, its store written directly."""

    def __init__(self, ctx: click.Context, directory: str) -> None:
        self.ctx = ctx
        self.directory = directory
        self.config: HostConfig = load_host(directory)
        self.door = Door.of(ctx)
        self.running = host_answers(self.config.layout.socket_path, self.door)

    def views(self, kind: _Kind, *, retired: bool, key: str | None = None) -> list[dict[str, Any]]:
        """The stopped host's records of ``kind`` as its routes view them (:func:`host_records_stopped.views`)."""
        from blizzard.runner.cli import host_records_stopped

        return host_records_stopped.views(self.ctx, self.config, kind.kind, retired=retired, key=key)

    def write(self, kind: _Kind, what: str, act: RecordAct) -> tuple[HostRecord, HostRecord | None]:
        """``act`` on the stopped host's ``kind`` service, holding its directory."""
        from blizzard.runner.cli import host_records_stopped

        return host_records_stopped.write(self.ctx, self.config, self.door, kind.kind, what, act)

    def reach(self, verb: str) -> Any:
        return RunnerDaemon.reach(verb, self.directory, None, self.door)


def _report(kind: _Kind, host: _Host, done: str, key: str, revision: int, *, wrote: bool, where: str) -> None:
    if not wrote:
        stands = "already stands so" if done == "edited" else f"is {done} already"
        click.echo(f"{kind.kind} {key} {stands} at revision {revision}; nothing was written")
        return
    if host.running:
        click.echo(f"{kind.kind} {key} {done} at revision {revision} through the running host at {where}")
        return
    click.echo(
        f"{kind.kind} {key} {done} at revision {revision} in the stopped host's store at {host.config.db_url}; the "
        "host takes it up at its next start"
    )


def edit_record(
    ctx: click.Context, kind: _Kind, directory: str, key: str, body: Mapping[str, object], *, verb: str
) -> None:
    """Sparse-merge ``body`` — a ``None`` value returning its key to its default — into ``kind`` record ``key`` at
    the revision it is read at, through the running host or into the stopped host's store, and say which."""
    request = _validated(kind.patch, body)
    host = _Host(ctx, directory)
    what = f"edit {kind.kind} {key}"
    if host.running:
        with host.reach(verb) as daemon:
            _, before = read_answer(daemon, daemon.send_to_host("get", kind.route(key)), kind.view, what)
            read = _read_revision(daemon, before, what)
            response = daemon.send_to_host(
                "patch", kind.route(key), json_body=dict(body), headers={"If-Match": str(read)}
            )
            _, view = read_answer(daemon, response, kind.view, what)
            revision = _written_revision(daemon, view, what)
            where = daemon.where
        _report(kind, host, "edited", key, revision, wrote=revision != read, where=where)
        return
    from blizzard.runner.cli.host_records_stopped import editing

    sets, cleared = request.stated()
    record, held = host.write(kind, what, editing(key, sets, cleared))
    _report(
        kind, host, "edited", key, record.revision, wrote=held is None or record.revision != held.revision, where=""
    )


def _record_group(kind: _Kind, name: str, metavar: str, noun: str) -> click.Group:
    @click.group(name, cls=GetGroup, help=f"Create, read, edit, retire and enable this host's {noun}s.")
    def group() -> None:
        pass

    @group.command(
        "create",
        help=f"Create {noun} {metavar} from KEY=VALUE settings, each VALUE a TOML literal, "
        f"named as its [[{kind.kind}]] table names them; judged as the host file is at boot.",
    )
    @click.argument("key", metavar=metavar)
    @click.argument("pairs", nargs=-1, metavar="[KEY=VALUE]...")
    @_DIR_OPTION
    @click.pass_context
    def create(ctx: click.Context, key: str, pairs: tuple[str, ...], directory: str) -> None:
        body = {key_name(kind.kind): key, **_settings(pairs)}
        request = _validated(kind.create, body)
        host = _Host(ctx, directory)
        what = f"create {kind.kind} {key}"
        if host.running:
            with host.reach(f"{name} create") as daemon:
                response = daemon.send_to_host("post", kind.route(), json_body=body)
                _, view = read_answer(daemon, response, kind.view, what)
                revision = _written_revision(daemon, view, what)
                where = daemon.where
            _report(kind, host, "created", key, revision, wrote=True, where=where)
            return
        from blizzard.runner.cli.host_records_stopped import creating

        sets, _ = request.stated()
        record, _ = host.write(kind, what, creating(key, sets))
        _report(kind, host, "created", record.key, record.revision, wrote=True, where="")

    @group.command("list", help=f"List this host's {noun}s; --retired lists the retired ones too.")
    @click.option("--retired", is_flag=True, help="Include retired records.")
    @_DIR_OPTION
    @click.pass_context
    def list_(ctx: click.Context, retired: bool, directory: str) -> None:
        host = _Host(ctx, directory)
        if host.running:
            with host.reach(f"{name} list") as daemon:
                suffix = "?retired=true" if retired else ""
                response = daemon.send_to_host("get", kind.route() + suffix)
                _echo(read_answer(daemon, response, kind.listing, f"list {noun}s")[0])
            return
        _echo({"items": host.views(kind, retired=retired)})

    @group.command("get", help=f"Print {noun} {metavar}, retired or not.")
    @click.argument("key", metavar=metavar)
    @_DIR_OPTION
    @click.pass_context
    def get(ctx: click.Context, key: str, directory: str) -> None:
        host = _Host(ctx, directory)
        if host.running:
            with host.reach(f"{name} get") as daemon:
                response = daemon.send_to_host("get", kind.route(key))
                _echo(read_answer(daemon, response, kind.view, f"read {kind.kind} {key}")[0])
            return
        views = host.views(kind, retired=True, key=key)
        if not views:
            raise click.ClickException(f"the stopped host's store holds no {kind.kind} {key!r}")
        _echo(views[0])

    @group.command(
        "edit",
        help=f"Set each KEY=VALUE of {noun} {metavar}, each VALUE a TOML literal, and return each "
        "--unset KEY to its default; every other setting stands. A retired record stays retired.",
    )
    @click.argument("key", metavar=metavar)
    @click.argument("pairs", nargs=-1, metavar="[KEY=VALUE]...")
    @click.option("--unset", "unsets", multiple=True, metavar="KEY", help="Return KEY to its default; repeatable.")
    @_DIR_OPTION
    @click.pass_context
    def edit(ctx: click.Context, key: str, pairs: tuple[str, ...], unsets: tuple[str, ...], directory: str) -> None:
        body: dict[str, object] = {**_settings(pairs), **dict.fromkeys(unsets)}
        if not body:
            raise click.UsageError("give a KEY=VALUE to set or an --unset KEY")
        edit_record(ctx, kind, directory, key, body, verb=f"{name} edit")

    def lifecycle(verb: str, done: str, help_text: str) -> None:
        @group.command(verb, help=help_text)
        @click.argument("key", metavar=metavar)
        @_DIR_OPTION
        @click.pass_context
        def command(ctx: click.Context, key: str, directory: str) -> None:
            host = _Host(ctx, directory)
            what = f"{verb} {kind.kind} {key}"
            if host.running:
                with host.reach(f"{name} {verb}") as daemon:
                    _, before = read_answer(daemon, daemon.send_to_host("get", kind.route(key)), kind.view, what)
                    read = _read_revision(daemon, before, what)
                    _, view = read_answer(daemon, daemon.send_to_host("post", kind.route(key, verb)), kind.view, what)
                    revision = _written_revision(daemon, view, what)
                    where = daemon.where
                _report(kind, host, done, key, revision, wrote=revision != read, where=where)
                return
            from blizzard.runner.cli.host_records_stopped import lifecycle as lifecycle_act

            record, held = host.write(kind, what, lifecycle_act(verb, key))
            wrote = held is None or record.revision != held.revision
            _report(kind, host, done, key, record.revision, wrote=wrote, where="")

    lifecycle(
        "retire",
        "retired",
        f"Retire {noun} {metavar}, keeping its record and history; the host stops serving it. "
        "Of a retired one, writes nothing.",
    )
    lifecycle("enable", "enabled", f"Reverse the retirement of {noun} {metavar}. Of an enabled one, writes nothing.")
    return group


workspace_group = _record_group(WORKSPACE, "workspace", "ID", "workspace")
subscription_group = _record_group(_SUBSCRIPTION, "subscription", "SLUG", "subscription")
