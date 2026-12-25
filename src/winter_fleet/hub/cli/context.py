"""The hub an operator verb talks to, and how it prints what comes back."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any, Protocol, cast

import click
from pydantic import TypeAdapter

from winter_fleet.cli.answer import decode_answer as _decode_answer
from winter_fleet.cli.answer import peer_address
from winter_fleet.cli.collaborators import ClientFactory, HTTPError, Response
from winter_fleet.cli.operator_trace import ITraceHeaders
from winter_fleet.cli.refusal import refusal_of
from winter_fleet.foundation.operator_sessions import IReadSessionStore
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.setting_names import HUB_TENANT, HUB_URL
from winter_fleet.foundation.tenants import TENANT_HEADER
from winter_fleet.wire.auth import AUTHENTICATION_TYPES
from winter_fleet.wire.flags import FLAG_OFF
from winter_fleet.wire.headers import DOOR_HEADER
from winter_fleet.wire.me import MeResponse, MeTenant
from winter_fleet.wire.problem_reading import ProblemReading, is_kind
from winter_fleet.wire.project import PROJECT_REQUIRED
from winter_fleet.wire.tenant import NO_SUCH_TENANT, TENANT_NOT_FOUND, TENANT_REQUIRED


class View(Protocol):
    def lines(self) -> Iterable[str]: ...


class _CursorPage(Protocol):
    @property
    def next_cursor(self) -> str | None: ...


class _BeforePage(Protocol):
    @property
    def next_before(self) -> Any: ...


#: Accepts any JSON value — for a write whose answer ``--json`` echoes and no verb reads.
_ANY_JSON: TypeAdapter[Any] = TypeAdapter(Any)
_ME = TypeAdapter(MeResponse)


# The hub the client verbs talk to: ``WH_URL`` (or its deprecated ``BZ_HUB_URL``) overrides the colocated default
# (band +2).
ENV_HUB_URL = HUB_URL.name
DEFAULT_HUB_URL = "http://127.0.0.1:8421"
# The tenant the tenant-scoped verbs act in: ``--tenant`` overrides it; an empty value counts as unset.
ENV_HUB_TENANT = HUB_TENANT.name
CLIENT_TIMEOUT = 15.0

#: The actionable hint a verb's own unnamed 401 maps to.
_LOGIN_HINT = "not authenticated — run `blizzard hub login`"

#: The fallback a verb's own unnamed 403 falls back to when the body carries no ``detail``.
_FORBIDDEN_FALLBACK = "forbidden"

#: The ``detail.code`` a hub before problem details answered, on a refusal that carried no ``type``.
_LEGACY_TENANT_REQUIRED = "tenant_required"
_LEGACY_PROJECT_REQUIRED = "project_required"
_LEGACY_FLAG_OFF = "flag_off"


def decode_answer[T](response: Response, adapter: TypeAdapter[T], *, operation: str, hub_url: str) -> tuple[Any, T]:
    """The hub's success answer as ``(raw body, value)``: the value validated against the route's served response
    model, the raw body for ``--json`` to print unchanged. An answer that is not JSON or does not fit the model raises
    the one sanitized ``<operation>: unreadable answer from the hub at <origin>`` line
    (``bzh:clients-decode-answers``)."""
    return _decode_answer(response, adapter, verb=operation, peer="the hub", where=hub_url)


@dto
@dataclass(frozen=True)
class RawBody:
    """A request body sent as it is, under its own ``Content-Type`` — for a document the hub decodes itself."""

    content: bytes
    media_type: str


@dataclass(frozen=True)
class CliContext:
    """One operator verb's invocation — the resolved hub, the read-only local session
    seam (``bzh:controller-read-only``), where its requests' trace headers come from, whether to print JSON,
    and the tenant the call names — ``None`` leaves it to the hub, which acts in the caller's only membership."""

    hub_url: str
    session_reader: IReadSessionStore
    trace: ITraceHeaders
    client_factory: ClientFactory
    as_json: bool = False
    tenant: str | None = None

    @classmethod
    def of(
        cls,
        hub_url: str | None,
        session_reader: IReadSessionStore,
        trace: ITraceHeaders,
        client_factory: ClientFactory,
        as_json: bool = False,
        tenant: str | None = None,
    ) -> CliContext:
        return cls(
            hub_url=hub_url or HUB_URL.read() or DEFAULT_HUB_URL,
            session_reader=session_reader,
            trace=trace,
            client_factory=client_factory,
            as_json=as_json,
            tenant=tenant,
        )

    def get(
        self,
        path: str,
        operation: str,
        *,
        params: dict[str, str] | None = None,
    ) -> Response:
        return self._verb("get", path, operation, params=params)

    def decode[T](self, response: Response, adapter: TypeAdapter[T], operation: str) -> tuple[Any, T]:
        """:func:`decode_answer` for this context's hub: ``(raw body, value)``."""
        return decode_answer(response, adapter, operation=operation, hub_url=self.hub_url)

    def decode_rows[P, R](
        self,
        path: str,
        operation: str,
        *,
        page: TypeAdapter[P],
        rows: Callable[[P], Sequence[R]],
        key: str | None,
        params: dict[str, str] | None = None,
    ) -> tuple[Any, P, list[tuple[Any, R]]]:
        """Read a container and pair each original row with its decoded interpretation."""
        raw, value = self.decode(self.get(path, operation, params=params), page, operation)
        raw_rows: object = (
            raw if key is None else cast(dict[str, Any], raw).get(key, []) if isinstance(raw, dict) else None
        )
        typed_rows = rows(value)
        if not isinstance(raw_rows, list) or len(cast(list[Any], raw_rows)) != len(typed_rows):
            raise click.ClickException(
                f"{operation}: unreadable answer from the hub at {peer_address(self.hub_url)} (1 validation error)"
            )
        return cast(Any, raw), value, list(zip(cast(list[Any], raw_rows), typed_rows, strict=True))

    def get_all[P: _CursorPage, R](
        self,
        path: str,
        operation: str,
        *,
        page: TypeAdapter[P],
        rows: Callable[[P], Sequence[R]],
        key: str,
        params: dict[str, str] | None = None,
        limit: int = 1000,
        on_page: Callable[[P], None] | None = None,
    ) -> list[tuple[Any, R]]:
        """Read all cursor pages of ``limit`` rows as original and decoded row pairs, handing each decoded page to
        ``on_page``. Only a null ``next_cursor`` ends the walk: a short or empty page does not."""
        page_params = dict(params or {})
        page_params["limit"] = str(limit)
        pairs: list[tuple[Any, R]] = []
        while True:
            _, value, batch = self.decode_rows(path, operation, page=page, rows=rows, key=key, params=page_params)
            if on_page is not None:
                on_page(value)
            pairs.extend(batch)
            if value.next_cursor is None:
                return pairs
            page_params["cursor"] = value.next_cursor

    def get_before_pages[P: _BeforePage, R](
        self,
        path: str,
        operation: str,
        *,
        page: TypeAdapter[P],
        rows: Callable[[P], Sequence[R]],
        key: str,
        params: dict[str, str] | None = None,
        want: int | None,
        first_page_only: bool = False,
    ) -> tuple[list[tuple[Any, R]], Any]:
        """Read keyset pages as row pairs and return the final continuation."""
        page_params = dict(params or {})
        cap = int(page_params["limit"]) if "limit" in page_params else None
        pairs: list[tuple[Any, R]] = []
        while True:
            if want is not None and not first_page_only:
                remaining = want - len(pairs)
                page_params["limit"] = str(remaining if cap is None else min(remaining, cap))
            _, value, batch = self.decode_rows(path, operation, page=page, rows=rows, key=key, params=page_params)
            pairs.extend(batch)
            next_before = value.next_before
            if next_before is None or first_page_only or (want is not None and len(pairs) >= want):
                return pairs, next_before
            page_params["before"] = str(next_before)

    def post(
        self,
        path: str,
        operation: str,
        *,
        json_body: object | None = None,
        timeout: float = CLIENT_TIMEOUT,
        if_match: int | None = None,
        door: bool = False,
        params: dict[str, str] | None = None,
        raw_body: RawBody | None = None,
    ) -> Response:
        return self._verb(
            "post",
            path,
            operation,
            json_body=json_body,
            params=params,
            timeout=timeout,
            if_match=if_match,
            door=door,
            raw_body=raw_body,
        )

    def patch(
        self,
        path: str,
        operation: str,
        *,
        json_body: object | None = None,
        if_match: int | None = None,
        door: bool = False,
    ) -> Response:
        return self._verb("patch", path, operation, json_body=json_body, if_match=if_match, door=door)

    def put(
        self,
        path: str,
        operation: str,
        *,
        json_body: object | None = None,
        if_match: int | None = None,
        door: bool = False,
    ) -> Response:
        return self._verb("put", path, operation, json_body=json_body, if_match=if_match, door=door)

    def delete(
        self,
        path: str,
        operation: str,
        *,
        json_body: object | None = None,
        params: dict[str, str] | None = None,
        if_match: int | None = None,
        door: bool = False,
    ) -> Response:
        return self._verb("delete", path, operation, json_body=json_body, params=params, if_match=if_match, door=door)

    def stream(
        self,
        path: str,
        operation: str,
        *,
        params: dict[str, str] | None = None,
    ) -> Iterator[str]:
        """A ``GET`` read one decoded line at a time. Any refusal raises before the first
        line, through the same common refusals as :meth:`send` and then :meth:`check`."""
        full_url = f"{self.hub_url.rstrip('/')}{path}"
        try:
            with (
                self.client_factory(timeout=CLIENT_TIMEOUT) as client,
                client.stream("GET", full_url, params=params, headers=self._headers() or None) as resp,
            ):
                if resp.status_code >= 400:
                    resp.read()
                self._refuse_common(resp)
                self.check(resp, operation)
                yield from resp.iter_lines()
        except HTTPError as exc:
            raise self.failed(operation, exc) from exc

    def send(
        self,
        method: str,
        path: str,
        *,
        json_body: object | None = None,
        params: dict[str, str] | None = None,
        timeout: float = CLIENT_TIMEOUT,
        if_match: int | None = None,
        door: bool = False,
        raw_body: RawBody | None = None,
    ) -> Response:
        """The call itself, its status left for the caller to read — except the refusals no
        verb answers itself, which raise here: the tenant (:meth:`_refuse_tenant`), a missing
        project (:meth:`_refuse_project`), and a feature flag that is off (:meth:`_refuse_flag_off`)."""
        full_url = f"{self.hub_url.rstrip('/')}{path}"
        kwargs: dict[str, Any] = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if raw_body is not None:
            kwargs["content"] = raw_body.content
        if params is not None:
            kwargs["params"] = params
        headers = self._headers(door=door)
        if raw_body is not None:
            headers["Content-Type"] = raw_body.media_type
        if if_match is not None:
            headers["If-Match"] = str(if_match)
        if headers:
            kwargs["headers"] = headers
        try:
            with self.client_factory(timeout=timeout) as client:
                resp = client.request(method.upper(), full_url, **kwargs)
        except HTTPError as exc:
            raise self.failed(f"{method.upper()} {path}", exc) from exc
        self._refuse_common(resp)
        return resp

    def _refuse_common(self, resp: Response) -> None:
        """Raise the refusals no verb answers itself, reading the body once."""
        if _succeeded(resp):
            return
        reading = refusal_of(resp)
        self._refuse_tenant(reading)
        self._refuse_project(reading)
        self._refuse_flag_off(reading)

    def check(self, resp: Response, operation: str) -> None:
        """Raise a ``ClickException`` for an error response, in the hub's own words — its ``detail``, else its
        ``title``. An authentication refusal hints at login; a response with no words of its own reports the failure."""
        if _succeeded(resp):
            return
        reading = refusal_of(resp)
        if reading.type in AUTHENTICATION_TYPES or (
            # Old-hub fallback for a body with no problem type; removed with the other old-hub fallbacks at 0.6.
            # ast-grep-ignore: bzh:cli-refusal-body-confined
            reading.type is None and resp.status_code == HTTPStatus.UNAUTHORIZED
        ):
            raise click.ClickException(_LOGIN_HINT)
        if reading.message is not None:
            raise click.ClickException(reading.message)
        # Old-hub fallback for a body with no problem type; removed with the other old-hub fallbacks at 0.6.
        # ast-grep-ignore: bzh:cli-refusal-body-confined
        if reading.type is None and resp.status_code == HTTPStatus.FORBIDDEN:
            raise click.ClickException(_FORBIDDEN_FALLBACK)
        try:
            resp.raise_for_status()
        except HTTPError as exc:
            raise self.failed(operation, exc) from exc

    def failed(self, operation: str, exc: Exception) -> click.ClickException:
        return click.ClickException(f"{operation} failed: {exc}")

    def echo_json(self, payload: object) -> None:
        click.echo(json.dumps(payload))

    def show(self, payload: object, view: View) -> None:
        """Print what a verb read: the raw ``payload`` under ``--json``, else the view's
        lines — never both, so a payload no view could format still prints raw."""
        if self.as_json:
            self.echo_json(payload)
            return
        for line in view.lines():
            click.echo(line)

    def show_lines(self, payload: object, *lines: str) -> None:
        """:meth:`show` for output small enough that a verb composes it inline."""
        if self.as_json:
            self.echo_json(payload)
            return
        for line in lines:
            click.echo(line)

    def finish(self, resp: Response, message: str, operation: str, *, answer: TypeAdapter[Any] = _ANY_JSON) -> None:
        """Echo a write verb's result: the raw body under ``--json`` — read through the decoder as ``operation``'s
        answer against the route's model ``answer`` — else a static success line that never has to parse the body."""
        if self.as_json:
            raw, _ = self.decode(resp, answer, operation)
            self.echo_json(raw)
            return
        click.echo(message)

    def _verb(
        self,
        method: str,
        path: str,
        operation: str,
        *,
        json_body: object | None = None,
        params: dict[str, str] | None = None,
        timeout: float = CLIENT_TIMEOUT,
        if_match: int | None = None,
        door: bool = False,
        raw_body: RawBody | None = None,
    ) -> Response:
        resp = self.send(
            method,
            path,
            json_body=json_body,
            params=params,
            timeout=timeout,
            if_match=if_match,
            door=door,
            raw_body=raw_body,
        )
        self.check(resp, operation)
        return resp

    def _refuse_tenant(self, reading: ProblemReading) -> None:
        """Raise when the hub refuses the tenant the call acts in, before a verb can read the status code as its own:
        a ``tenant-required`` refusal (the caller belongs to several tenants and the call named none), or a
        ``tenant-not-found`` one for the tenant ``--tenant`` named. Either lists the caller's tenants from ``/api/me``,
        ids beside names. A ``tenant-not-found`` on a call naming no tenant stays the hub's own words: it is the caller
        holding no membership, or a hub-level verb's own tenant argument."""
        if is_kind(reading, TENANT_REQUIRED, _LEGACY_TENANT_REQUIRED):
            raise self._tenant_refusal(
                "you belong to several tenants — name the one to act in with --tenant <tenant_id>"
            )
        if reading.type == TENANT_NOT_FOUND:
            if self.tenant is None:
                raise click.ClickException(reading.message or NO_SUCH_TENANT)
            raise self._tenant_refusal(
                f"no tenant {self.tenant} you can enter — it does not exist, it is closed, or you are not its member"
            )

    def _refuse_project(self, reading: ProblemReading) -> None:
        """Raise :func:`project_required` on a ``project-required`` refusal, with the projects it carries."""
        if is_kind(reading, PROJECT_REQUIRED, _LEGACY_PROJECT_REQUIRED):
            raise project_required(_projects_of(reading))

    def _refuse_flag_off(self, reading: ProblemReading) -> None:
        """Raise on a ``flag-off`` refusal — the route is held behind a flag that is off — in its own words."""
        if is_kind(reading, FLAG_OFF, _LEGACY_FLAG_OFF):
            raise click.ClickException(reading.message or "not available yet: its flag is off")

    def _tenant_refusal(self, headline: str) -> click.ClickException:
        """``headline``, then the tenants the caller can name with ``--tenant``. ``/api/me`` is asked without the
        refused tenant's header, which would refuse it too."""
        me = replace(self, tenant=None).send("get", "/api/me")
        tenants = self._tenants_of(me) if me.status_code == HTTPStatus.OK else []
        lines = [headline]
        if tenants:
            lines.append("your tenants:")
            lines.extend(f"  {t.tenant_id}  {t.name}  ({t.role})" for t in tenants)
        return click.ClickException("\n".join(lines))

    def _tenants_of(self, me: Response) -> list[MeTenant]:
        """The tenants of an ``/api/me`` answer. An answer this CLI cannot read lists none: the refusal that asked
        for them keeps its own headline."""
        try:
            _, value = self.decode(me, _ME, "GET /me")
        except click.ClickException:
            return []
        return value.tenants

    def _headers(self, *, door: bool = False) -> dict[str, str]:
        """``X-Winter-Door: cli`` when ``door``; the ``Authorization: Bearer`` header
        for this hub — absent when the local session store holds none, so every verb keeps working
        with no login; ``X-Winter-Tenant`` only when the call names its tenant; and the running
        operator command's ``traceparent`` when it is traced."""
        token = self.session_reader.load(self.hub_url)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        door_header = {DOOR_HEADER: "cli"} if door else {}
        tenant_header = {TENANT_HEADER: self.tenant} if self.tenant else {}
        return {**door_header, **headers, **tenant_header, **self.trace.headers()}


def _succeeded(resp: Response) -> bool:
    """Whether ``resp`` is a ``2xx`` — an unfollowed redirect is not a success a verb may report."""
    return HTTPStatus.OK <= resp.status_code < HTTPStatus.MULTIPLE_CHOICES


def project_required(projects: list[dict[str, str]]) -> click.ClickException:
    """The refusal of a call that needs a project and named none while the tenant holds several: ``projects``
    (each with ``project_id``, ``slug`` and ``name``) listed, ids beside slugs and names, asking for ``--project``."""
    lines = ["this tenant holds several projects — name the one to act in with --project <id|slug>"]
    if projects:
        lines.append("its projects:")
        lines.extend(f"  {p['project_id']}  {p['slug']}  {p['name']}" for p in projects)
    return click.ClickException("\n".join(lines))


def _projects_of(reading: ProblemReading) -> list[dict[str, str]]:
    """The ``projects`` rows of a ``project-required`` refusal that carry an id, a slug and a name."""
    detail = reading.detail
    rows = reading.members.get("projects")
    if rows is None and isinstance(detail, dict):
        rows = cast(dict[str, object], detail).get("projects")
    if not isinstance(rows, list):
        return []
    keys = ("project_id", "slug", "name")
    return [
        {k: str(row[k]) for k in keys}
        for entry in cast(list[object], rows)
        if isinstance(entry, dict)
        for row in [cast(dict[str, object], entry)]
        if all(row.get(k) for k in keys)
    ]
