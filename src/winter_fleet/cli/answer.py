"""Decode a daemon's answer without exposing its contents or credentials in CLI diagnostics."""

from __future__ import annotations

import re
from typing import Any

import click
from pydantic import TypeAdapter, ValidationError

from winter_fleet.cli.collaborators import Response


def peer_address(where: str) -> str:
    """The socket or URL origin identifying a daemon, without URL credentials or other secrets.

    A URL's host is what follows its last ``@``: a password written with an unencoded ``/``, ``?`` or ``#`` would
    otherwise read as the host. Plain string handling, so a URL nothing can parse is still safe to name."""
    scheme, separator, rest = where.partition("://")
    if not separator:
        return where if _is_socket_path(where) else where.rpartition("@")[2]
    return f"{scheme.lower()}://{_AUTHORITY_END.split(rest.rpartition('@')[2], maxsplit=1)[0]}"


def _is_socket_path(where: str) -> bool:
    """Whether a ``where`` with no scheme is a socket path, whose ``@`` is part of a directory's name."""
    return where.endswith(".sock") or (where.startswith(("/", "./", "../")) and not where.startswith("//"))


_AUTHORITY_END = re.compile(r"[/?#]")

#: The userinfo of a URL written anywhere inside a text: everything up to the last ``@`` of its unbroken run.
_URL_USERINFO = re.compile(r"(?<=://)\S*@")


def redact_credentials(text: str) -> str:
    """``text`` with the userinfo dropped from every URL in it."""
    return _URL_USERINFO.sub("", text)


def decode_answer[T](
    response: Response,
    adapter: TypeAdapter[T],
    *,
    verb: str | None,
    peer: str,
    where: str,
    remedy: str | None = None,
) -> tuple[Any, T]:
    """Return both the original JSON value and its validated interpretation.

    A failure is led by ``verb``, or by the exchange itself as ``METHOD /path`` (the ``/api`` prefix dropped) when
    ``verb`` is ``None``. It names ``peer`` at the sanitized ``where`` and carries only an invalid-JSON note or a
    validation-error count, never a value from the answer. ``remedy``, when given, follows the address as
    ``— <remedy>``.
    """
    where = peer_address(where)
    try:
        raw = response.json()
    except (ValueError, UnicodeDecodeError):
        raise click.ClickException(
            _unreadable(verb or _exchange(response), peer, where, remedy, "invalid JSON")
        ) from None
    try:
        value = adapter.validate_python(raw)
    except ValidationError as exc:
        count = exc.error_count()
        summary = f"{count} validation {'error' if count == 1 else 'errors'}"
        raise click.ClickException(_unreadable(verb or _exchange(response), peer, where, remedy, summary)) from None
    return raw, value


def _unreadable(verb: str, peer: str, where: str, remedy: str | None, summary: str) -> str:
    advice = f" — {remedy}" if remedy else ""
    return f"{verb}: unreadable answer from {peer} at {where}{advice} ({summary})"


def _exchange(response: Response) -> str:
    request = response.request
    return f"{request.method} {request.url.path.removeprefix('/api')}"
