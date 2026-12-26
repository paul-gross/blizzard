"""Conversation-local handoff of the current acknowledged wake."""

import asyncio
import secrets
import tempfile
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self

from pydantic import TypeAdapter

from winter_fleet.foundation.roles import adapter_model, domain_model


@domain_model
@dataclass(frozen=True)
class Wake:
    token: str = field(repr=False)
    url: str
    tenant: str
    traceparent: str
    worker_url: str


@adapter_model
@dataclass(frozen=True)
class WakeGrant:
    client: Path
    wake: Wake


_WIRE = TypeAdapter(WakeGrant)


class WakeSocket:
    def __init__(self, client: Path) -> None:
        if not client.is_absolute():
            raise ValueError("The pinned hub client must be an absolute path")
        self._client = client
        self.secret = secrets.token_urlsafe(32)
        self._wake: Wake | None = None
        self._ready = asyncio.Event()
        self._ready.set()  # Only a registered wake can await an acknowledgement.
        self._connections: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> Self:
        self._directory = tempfile.TemporaryDirectory()
        self.path = Path(self._directory.name) / "wake"
        try:
            self._server = await asyncio.start_unix_server(self._answer, self.path, limit=128)
        except BaseException:
            self._directory.cleanup()
            raise
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close_wake()
        self._server.close()
        for writer in self._connections:
            writer.close()
        self._directory.cleanup()
        await self._server.wait_closed()

    def register(self, wake: Wake) -> None:
        self.close_wake()
        self._ready = asyncio.Event()
        self._wake = wake

    def started(self) -> None:
        self._ready.set()

    def close_wake(self) -> None:
        self._wake = None
        self._ready.set()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._connections.add(writer)
        with closing(writer):
            try:
                async with asyncio.timeout(120):
                    supplied = await reader.readline()
                    if not secrets.compare_digest(supplied, self.secret.encode() + b"\n"):
                        return
                    ready = self._ready
                    await ready.wait()
                    if ready is self._ready and self._wake is not None:
                        writer.write(_WIRE.dump_json(WakeGrant(self._client, self._wake)))
                        await writer.drain()
            except (OSError, ValueError):
                return
            finally:
                self._connections.discard(writer)


async def request_grant(path: str, secret: str) -> WakeGrant | None:
    reader, writer = await asyncio.open_unix_connection(path)
    with closing(writer):
        writer.write(secret.encode() + b"\n")
        await writer.drain()
        reply = await reader.read()
    return _WIRE.validate_json(reply) if reply else None
