"""The local runner daemon an operator verb reaches, and the door it reaches it through."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

import click
from pydantic import TypeAdapter

from winter_fleet.cli.answer import peer_address, redact_credentials
from winter_fleet.cli.collaborators import (
    CliCollaborators,
    Client,
    ClientFactory,
    ConnectError,
    HTTPError,
    InvalidURL,
    Response,
)
from winter_fleet.cli.operator_trace import ITraceHeaders, OperatorTrace, running_host_command
from winter_fleet.cli.param_rank import ParamSource
from winter_fleet.cli.refusal import refusal_of
from winter_fleet.foundation.roles import collaborator, dto
from winter_fleet.runner.cli.answer import decode_answer
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.route_paths import runner_prefix
from winter_fleet.wire.flags import FLAG_OFF
from winter_fleet.wire.problem_reading import ProblemReading, is_kind
from winter_fleet.wire.runner_host import HostRunnerListResponse, HostRunnerView

# A machine-local round trip, so a hook-scale budget rather than the hub-client one.
LOCAL_CLIENT_TIMEOUT = 5.0


@dataclass(frozen=True)
class Door:
    """What a verb reaches the runner with: the trace its requests carry and the factory its clients come from."""

    trace: ITraceHeaders
    client_factory: ClientFactory
    #: The ``winter`` command to name instead of reaching a running host; ``None`` when the verb may reach one.
    instead: str | None = None

    @classmethod
    def of(cls, ctx: click.Context) -> Door:
        return cls(OperatorTrace.source(ctx), CliCollaborators.of(ctx).client_factory, running_host_command(ctx))

    def uds_client(self, sock: Path, *, timeout: float = LOCAL_CLIENT_TIMEOUT) -> Client:
        """A client reaching the runner over ``sock``; the base_url host is a placeholder."""
        return self.client_factory(
            base_url="http://runner", timeout=timeout, headers=self.trace.headers(), uds=str(sock)
        )


#: ``--runner``'s help, wherever a verb declares it.
RUNNER_HELP = "The host's runner to address, by name or id; may be omitted on a host of one runner."


def runner_option(command: Any) -> Any:
    """``--runner``: which of the host's runners a verb addresses, by name or id."""
    return click.option("--runner", "runner", default=None, help=RUNNER_HELP)(command)


@collaborator
@dataclass(frozen=True)
class RunnerDaemon:
    """One operator verb's door onto the runner's local API — its UDS socket, or TCP when
    an operator-supplied override names one. Never the store, and never the hub.

    A context manager: it closes the client and turns any transport failure inside the block
    into one ``verb: could not reach the runner at <where>``."""

    verb: str
    client: Client
    where: str
    #: The runner the operator named with ``--runner``, by name or id; ``None`` lets a host of one answer.
    selector: str | None = None
    #: The runner this door reaches, once the host has named it.
    _runner: dict[str, str] = field(default_factory=dict[str, str], compare=False, repr=False)

    @classmethod
    def reach(
        cls,
        verb: str,
        directory: str | None,
        runner_url: str | None,
        door: Door,
        runner: str | None = None,
    ) -> RunnerDaemon:
        """Ranked by where each value came from, see ``src/winter_fleet/cli/param_rank.py`` —
        only a tie on the command line between the two is ambiguous. A ``directory`` of ``None`` means no socket was
        named, so a given ``runner_url`` wins whatever its rank; naming neither is a caller's bug. Refused before any
        connection when ``door`` names a command to use instead."""
        if door.instead is not None:
            raise click.ClickException(
                f"{verb}: this works only while the runner host is stopped — use `{door.instead}` while it runs"
            )
        dir_source = ParamSource.of("directory")
        url_source = ParamSource.of("runner_url") if runner_url is not None else None

        if dir_source.on_commandline and url_source is not None and url_source.on_commandline:
            raise click.UsageError(
                "--dir and --runner-url are mutually exclusive: --dir names the socket, --runner-url TCP"
            )
        if runner_url is not None and url_source is not None and (directory is None or url_source > dir_source):
            if not runner_url.lower().startswith(("http://", "https://")):
                # Neither the URL nor its scheme is shown: a scheme-less ``user:password@host`` parses its user as one.
                raise click.ClickException(f"{verb}: the runner URL must start with http:// or https://")
            try:
                client = door.client_factory(
                    base_url=runner_url, timeout=LOCAL_CLIENT_TIMEOUT, headers=door.trace.headers()
                )
            except InvalidURL:
                # Neither the URL nor the parse error is shown: an unparseable URL has no userinfo to cut out reliably.
                raise click.ClickException(f"{verb}: the runner URL is not a valid URL") from None
            return cls(verb, client, peer_address(runner_url), runner)

        if directory is None:
            raise ValueError("a runner daemon is reached by a directory or a URL, and neither was named")
        sock = HostLayout(Path(directory)).socket_path
        if not sock.exists():
            # No degraded read path — an absent socket is a daemon-not-running diagnostic,
            # never a reason to fall back to reading the store.
            raise click.ClickException(
                f"no runner daemon is serving at {sock} — start one with `winter-fleet runner host --dir {directory}`"
            )
        return cls(verb, door.uds_client(sock), str(sock), runner)

    def __enter__(self) -> RunnerDaemon:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> Literal[False]:
        """``Literal[False]``, not ``bool``: never swallowing is what keeps names bound after the block."""
        self.client.close()
        if isinstance(exc, HTTPError):
            raise self.unreachable(exc) from exc
        return False

    def get(self, path: str, *, params: dict[str, str] | None = None) -> Response:
        """``GET`` the runner's own ``path``, raising on a non-2xx answer."""
        return self._call("get", self.runner_path(path), params=params)

    def post(self, path: str, *, json_body: object | None = None) -> Response:
        return self._call("post", self.runner_path(path), json_body=json_body)

    def patch(self, path: str, *, json_body: object | None = None) -> Response:
        return self._call("patch", self.runner_path(path), json_body=json_body)

    def send(
        self, method: str, path: str, *, json_body: object | None = None, headers: dict[str, str] | None = None
    ) -> Response:
        """``method`` on the runner's own ``path``, whatever it answers."""
        return self.send_to_host(method, self.runner_path(path), json_body=json_body, headers=headers)

    def send_to_host(
        self, method: str, path: str, *, json_body: object | None = None, headers: dict[str, str] | None = None
    ) -> Response:
        """``method`` on the host's own ``path``, at its root, whatever it answers."""
        kwargs: dict[str, object] = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if headers is not None:
            kwargs["headers"] = headers
        return getattr(self.client, method)(path, **kwargs)

    def get_from_host(self, path: str) -> Response:
        """``GET`` the host's own ``path``, at its root, raising on a non-2xx answer."""
        return self._call("get", path)

    def runner_path(self, path: str) -> str:
        """``path`` under the prefix of the runner this door reaches."""
        return runner_prefix(self.runner_id()) + path

    def runner_id(self) -> str:
        """The id of the runner this door addresses, resolved against the host's runner list once: the one ``--runner``
        names by name or id, or the host's only runner when it is omitted. Fails naming the host's runners when the
        selector matches none or, omitted, the host holds several; fails on one not served, as starting or halted."""
        if "id" not in self._runner:
            self._runner["id"] = self._resolve_runner_id()
        return self._runner["id"]

    def refusal(self, response: Response) -> ProblemReading | None:
        """The refusal ``response`` carries, read for its problem ``type``; ``None`` when it is a success answer."""
        return None if response.is_success else refusal_of(response)

    def refusal_words(self, response: Response, reading: ProblemReading) -> str:
        """A refusal no verb knows by its ``type``, in words: the host's message, each failing setting, and the type;
        the HTTP status stands in for a message the body does not carry."""
        words = reading.message or f"HTTP {response.status_code} {response.reason_phrase}"
        errors = reading.members.get("errors")
        if errors:
            words += f": {json.dumps(errors)}"
        return f"{words} ({reading.type})" if reading.type else words

    def refused(self, response: Response, reading: ProblemReading) -> click.ClickException:
        """A refusal a verb does not know by its ``type``, as an error led by the verb; a verb with its own lead-in
        words one through ``refusal_words``."""
        return click.ClickException(f"{self.verb}: {self.refusal_words(response, reading)}")

    def decode_answer[T](self, response: Response, adapter: TypeAdapter[T]) -> tuple[Any, T]:
        """Decode an answer naming the host this verb reached."""
        return decode_answer(response, adapter, where=self.where)

    def _resolve_runner_id(self) -> str:
        _, answer = self.decode_answer(self._call("get", "/api/host/runners"), TypeAdapter(HostRunnerListResponse))
        items = answer.items
        if self.selector is not None:
            matched = [item for item in items if self.selector in (item.name, item.runner_id)]
            if not matched:
                raise click.ClickException(
                    f"{self.verb}: the host at {self.where} holds no runner {self.selector!r}: {_named(items)}"
                )
            if len(matched) > 1:
                raise click.ClickException(
                    f"{self.verb}: --runner {self.selector!r} matches several runners on the host at "
                    f"{self.where}, so name one by id: {_named(matched)}"
                )
            chosen = matched[0]
        elif len(items) == 1:
            chosen = items[0]
        elif items:
            raise click.ClickException(
                f"{self.verb}: the host at {self.where} holds several runners, so name one with --runner: "
                f"{_named(items)}"
            )
        else:
            raise click.ClickException(f"{self.verb}: the host at {self.where} serves no runner: none")
        # A runner its hub halts is still served, and its own views — the status naming why — still read.
        if not chosen.served:
            named = f"runner {chosen.name} ({chosen.runner_id or 'no id'})"
            condition = (
                "is starting: the host serves it once its tick has started it"
                if chosen.state == "starting"
                else f"is halted: {'; '.join(chosen.halted_reasons)}"
            )
            held = (
                f"serves no runner: {named} {condition}"
                if all(not item.served for item in items)
                else f"holds {named}, which {condition}"
            )
            raise click.ClickException(f"{self.verb}: the host at {self.where} {held}")
        return str(chosen.runner_id)

    def unreachable(self, exc: Exception) -> click.ClickException:
        why = redact_credentials(str(exc))
        return click.ClickException(f"{self.verb}: could not reach the runner at {self.where} ({why})")

    def _call(
        self, method: str, path: str, *, json_body: object | None = None, params: dict[str, str] | None = None
    ) -> Response:
        kwargs: dict[str, object] = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if params is not None:
            kwargs["params"] = params
        resp = getattr(self.client, method)(path, **kwargs)
        if (reading := self.refusal(resp)) is not None:
            # A flag-off refusal is shown as the host's own words alone.
            if is_kind(reading, FLAG_OFF, "flag_off") and reading.message:
                raise click.ClickException(reading.message)
            raise self.refused(resp, reading)
        return resp


def _named(items: list[HostRunnerView]) -> str:
    return ", ".join(f"{item.name} ({item.runner_id or 'no id'}, {item.state})" for item in items) or "none"


@dto
@dataclass(frozen=True)
class DaemonTarget:
    """Which daemon a selected command's options name: ``--dir``, ``--runner-url`` and ``--runner``."""

    directory: str | None
    runner_url: str | None
    runner: str | None


@dataclass(frozen=True)
class DaemonDoor:
    """A selected command's way to its daemon: its target and what a :class:`Door` is built from.

    Called with a verb's label inside the command's body, it opens a fresh :class:`RunnerDaemon`, which
    ``RunnerDaemon.reach`` ranks by where each option came from."""

    target: DaemonTarget
    client_factory: ClientFactory
    trace: ITraceHeaders

    def __call__(self, verb: str) -> RunnerDaemon:
        target = self.target
        door = Door(self.trace, self.client_factory)
        return RunnerDaemon.reach(verb, target.directory, target.runner_url, door, target.runner)


def daemon_holding(sock: Path, door: Door, *, timeout: float = LOCAL_CLIENT_TIMEOUT) -> str | None:
    """What is holding the socket ``sock``, or ``None`` when nothing is — the single-owner guard's
    probe for a verb that writes or moves the store. Fail-closed: a socket that does not answer
    its health probe cleanly is still held."""
    if not sock.exists():
        return None
    try:
        with door.uds_client(sock, timeout=timeout) as client:
            response = client.get("/api/health")
    except ConnectError:
        return None  # a socket file an ungraceful exit left behind — nothing is listening on the corpse
    except HTTPError as exc:
        return f"something holds {sock} but did not answer its health probe ({exc})"
    if response.status_code != 200:
        return f"something holds {sock} and answered its health probe {response.status_code}"
    return f"a runner daemon is serving at {sock}"


def host_answers(sock: Path, door: Door) -> bool:
    """Whether a host answers its health probe on ``sock`` — a socket file with nothing listening, or anything that
    does not answer cleanly, is not one."""
    if not sock.exists():
        return False
    try:
        with door.uds_client(sock) as client:
            return client.get("/api/health").status_code == HTTPStatus.OK
    except (ConnectError, HTTPError):
        return False
