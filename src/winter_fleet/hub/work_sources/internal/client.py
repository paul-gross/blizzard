"""The HTTP client a tenant's configured work sources send over.

It owns the connection pool and nothing of any one source: no ``auth``, base URL, headers, or cookies. Each adapter
addresses and authenticates its own requests, so an edit to a source rebuilds its adapter and leaves the pool open.
Confined to ``internal/`` (``bzh:dependency-inversion``).
"""

from __future__ import annotations

from collections.abc import Iterator
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx2

from winter_fleet.foundation.platform_tracing.handle import IInstrumentClient
from winter_fleet.hub.domain.config.work_sources import DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS


class WorkSourceClient(httpx2.Client):
    """A tenant's one work-source client; its own type, so it keys apart from every other ``httpx2.Client``. Its
    timeout is the sources' default; each source's adapter sends its own on every request."""

    def __init__(self, *, transport: httpx2.BaseTransport | None = None) -> None:
        # Sources act with different credentials, so no cookie one answer sets may ride another's request.
        refuse_every_cookie = DefaultCookiePolicy(allowed_domains=[])
        super().__init__(
            timeout=DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS, cookies=CookieJar(refuse_every_cookie), transport=transport
        )


def open_work_source_client(instrument: IInstrumentClient) -> Iterator[WorkSourceClient]:
    """The tenant's work-source client, instrumented, closed when the tenant's scope closes."""
    client = WorkSourceClient()
    try:
        instrument(client)
        yield client
    finally:
        client.close()
