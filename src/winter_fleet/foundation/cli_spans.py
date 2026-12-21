"""The span a CLI command records, and how it is sent — stdlib only.

A command is a short-lived process, so this module imports neither ``httpx2`` nor
``opentelemetry``: the span is a plain record, encoded by hand as OTLP/JSON, and posted through a
client the caller hands in. Contract: ``blizzard-product:/delivered/tracing/platform-spans/spec/instrumentation.md``
§The CLI never pays for it."""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from winter_fleet.foundation.setting_names import (
    RUNNER_TRACE_DEBUG,
    RUNNER_TRACE_SEND_CAP_MS,
    SettingConflict,
    SettingName,
)
from winter_fleet.foundation.span_clock import Clock
from winter_fleet.foundation.trace_attributes import CHUNK_ID
from winter_fleet.foundation.trace_ids import SAMPLED, DerivedContext, format_traceparent

SCOPE_NAME = "blizzard.cli"
SCOPE_VERSION = "1"

ATTR_COMMAND = "blizzard.cli.command"
ATTR_EXIT_CODE = "process.exit.code"
ATTR_LEASE_ID = "blizzard.lease.id"

SERVICE_NAME = "blizzard-cli"

ENV_TRACE_DEBUG = RUNNER_TRACE_DEBUG
# A worker's send cap in whole milliseconds, for a host whose runner answers slower than the shipped cap — a loaded
# test machine. Unset, or anything but a positive integer, leaves the shipped cap.
ENV_TRACE_SEND_CAP_MS = RUNNER_TRACE_SEND_CAP_MS
# The whole send — connect, write, read — takes no longer: a worker's runner is local, an operator's collector is not.
SEND_CAP_SECONDS = 0.1
OPERATOR_SEND_CAP_SECONDS = 0.5

_KIND_INTERNAL = 1
_STATUS_ERROR = 2


class Poster(Protocol):
    """The slice of an HTTP client a send needs."""

    def post(self, url: str, *, content: bytes, headers: Mapping[str, str], timeout: float) -> object: ...


def _random_span_id() -> int:
    return secrets.randbits(64) or 1


def _random_trace_id() -> int:
    return secrets.randbits(128) or 1


@dataclass
class CliSpan:
    """One command's span, closed with the exit code: a child of a worker step's context, or — for
    an operator command — a root with a trace of its own."""

    trace_id: int
    parent_span_id: int | None
    span_id: int
    command: str
    chunk_id: str
    lease_id: str
    service_name: str
    clock: Clock
    start_ns: int
    flags: int = SAMPLED
    end_ns: int | None = None
    exit_code: int = 0

    @classmethod
    def open(
        cls,
        parent: DerivedContext,
        command: str,
        *,
        clock: Clock,
        chunk_id: str = "",
        lease_id: str = "",
        new_span_id: Callable[[], int] = _random_span_id,
    ) -> CliSpan:
        return cls(
            parent.trace_id,
            parent.span_id,
            new_span_id(),
            command,
            chunk_id,
            lease_id,
            SERVICE_NAME,
            clock,
            clock.now_ns(),
            parent.trace_flags,
        )

    @classmethod
    def root(
        cls,
        command: str,
        *,
        clock: Clock,
        service_name: str = SERVICE_NAME,
        new_id: Callable[[], int] = _random_trace_id,
        new_span_id: Callable[[], int] = _random_span_id,
    ) -> CliSpan:
        """A fresh, always-sampled trace with this span as its root."""
        return cls(new_id(), None, new_span_id(), command, "", "", service_name, clock, clock.now_ns())

    @property
    def traceparent(self) -> str:
        """The header that makes the receiving server span this span's child."""
        return format_traceparent(self.trace_id, self.span_id, self.flags)

    def finish(self, exit_code: int) -> None:
        self.exit_code = exit_code
        self.end_ns = self.clock.now_ns()

    def payload(self) -> dict[str, Any]:
        """The span as an OTLP/JSON ``ExportTraceServiceRequest`` body: hex ids, string-encoded
        epoch nanoseconds, and no attribute that could carry an argument or a message."""
        attributes = {ATTR_COMMAND: self.command}
        if self.chunk_id:
            attributes[CHUNK_ID] = self.chunk_id
        if self.lease_id:
            attributes[ATTR_LEASE_ID] = self.lease_id
        encoded = [_string(key, value) for key, value in attributes.items()]
        encoded.append({"key": ATTR_EXIT_CODE, "value": {"intValue": str(self.exit_code)}})
        span: dict[str, Any] = {
            "traceId": f"{self.trace_id:032x}",
            "spanId": f"{self.span_id:016x}",
            "name": self.command,
            "kind": _KIND_INTERNAL,
            "startTimeUnixNano": str(self.start_ns),
            "endTimeUnixNano": str(self.end_ns if self.end_ns is not None else self.start_ns),
            "attributes": encoded,
            "flags": self.flags,
        }
        if self.parent_span_id is not None:
            span["parentSpanId"] = f"{self.parent_span_id:016x}"
        if self.exit_code != 0:
            span["status"] = {"code": _STATUS_ERROR}
        return {
            "resourceSpans": [
                {
                    "resource": {"attributes": [_string("service.name", self.service_name)]},
                    "scopeSpans": [{"scope": {"name": SCOPE_NAME, "version": SCOPE_VERSION}, "spans": [span]}],
                }
            ]
        }


def _string(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def worker_send_cap(environ: Mapping[str, str]) -> float:
    """A worker send's cap in seconds: ``WR_TRACE_SEND_CAP_MS`` when it names a positive integer, else the
    shipped :data:`SEND_CAP_SECONDS`."""
    raw = ENV_TRACE_SEND_CAP_MS.read(environ) or ""
    return int(raw) / 1000 if raw.isdigit() and int(raw) > 0 else SEND_CAP_SECONDS


def send(
    client: Poster,
    url: str,
    span: CliSpan,
    *,
    headers: Mapping[str, str],
    cap: float = SEND_CAP_SECONDS,
    environ: Mapping[str, str] | None = None,
    debug: SettingName = ENV_TRACE_DEBUG,
) -> bool:
    """Post the span to ``url``, abandoning the daemon-thread post ``cap`` seconds in — a total
    deadline. Failures are swallowed and reach stderr only under ``debug``, the sending role's trace debug variable.
    Returns whether the post finished, so the caller knows the client is free to close."""
    environ = os.environ if environ is None else environ
    failure: list[str] = []

    def post() -> None:
        try:
            body = json.dumps(span.payload(), separators=(",", ":")).encode("utf-8")
            response = client.post(
                url,
                content=body,
                headers={"Content-Type": "application/json", **headers},
                timeout=cap,
            )
            status = getattr(response, "status_code", 200)
            if isinstance(status, int) and status >= 400:
                failure.append(f"the receiver answered {status}")
        except Exception as exc:
            failure.append(f"{type(exc).__name__}: {exc}")

    sender = threading.Thread(target=post, name="winter-fleet-cli-span", daemon=True)
    sender.start()
    sender.join(cap)
    finished = not sender.is_alive()
    if not finished:
        failure.append(f"no answer within {cap * 1000:.0f} ms")
    if failure and _set(debug, environ):
        print(f"blizzard: trace send failed ({failure[0]})", file=sys.stderr)
    return finished


def _set(debug: SettingName, environ: Mapping[str, str]) -> bool:
    """Whether the debug variable is on; two names that disagree only on their spelling of on count as on."""
    try:
        return bool(debug.read(environ))
    except SettingConflict:
        return True
