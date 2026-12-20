"""The GitHub work source bounds each request by its source's timeout; an unset one reads the default."""

from __future__ import annotations

from functools import partial

import httpx2

from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.config.work_sources import DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.github_work_source import GitHubWorkSource
from winter_fleet.hub.work_sources.source import WorkSourceError

_POINTER = WorkRef(source="widget", ref="12")
#: How long the forge takes to answer, in seconds.
_ANSWERS_AFTER = 5.0


def _slow_forge(seen: list[float]) -> httpx2.MockTransport:
    """A forge answering after :data:`_ANSWERS_AFTER`: a request whose read timeout is shorter times out."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        read = request.extensions["timeout"]["read"]
        seen.append(read)
        if read < _ANSWERS_AFTER:
            raise httpx2.ReadTimeout("timed out", request=request)
        return httpx2.Response(200, json={"data": {"repository": {"i12": {"title": "t", "body": "b"}}}})

    return httpx2.MockTransport(answer)


def _source(client: httpx2.Client, timeout: float | None = None) -> GitHubWorkSource:
    """A source over ``client``; with no ``timeout``, one constructed without stating any."""
    source = partial(
        GitHubWorkSource,
        client,
        api_base="http://forge",
        auth=httpx2.Auth(),
        source_id="widget",
        slug="widget",
        repo="acme/widget",
        web_base="x",
    )
    return source() if timeout is None else source(timeout=timeout)


def test_a_call_outliving_the_configured_timeout_fails() -> None:
    seen: list[float] = []
    source = _source(httpx2.Client(transport=_slow_forge(seen)), timeout=1.5)

    outcome = source.fetch_many([_POINTER], include_comments=False)[_POINTER]

    assert isinstance(outcome, WorkSourceError)
    assert seen == [1.5]


def test_a_call_inside_the_configured_timeout_succeeds() -> None:
    seen: list[float] = []
    source = _source(httpx2.Client(transport=_slow_forge(seen)), timeout=10.0)

    assert source.fetch(_POINTER).title == "t"
    assert seen == [10.0]


def test_an_unset_timeout_and_the_shared_client_read_the_one_default() -> None:
    seen: list[float] = []
    client = WorkSourceClient(transport=_slow_forge(seen))

    _source(client).fetch_many([_POINTER], include_comments=False)

    assert seen == [DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS]
    assert client.timeout.read == DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS
