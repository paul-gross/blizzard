"""A built work source carries its record's hold and timeout: the adapter sends the record's timeout on each request,
its binding holds reads for the record's hold, and a record setting neither reads both defaults."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialFields,
    IReadCredentialRepository,
    ResolvedCredential,
)
from winter_fleet.hub.domain.config.forges import (
    DEFAULT_RATE_RESERVE,
    ConfiguredForge,
    ForgeFields,
    ForgeId,
    IReadForgeRepository,
)
from winter_fleet.hub.domain.config.work_sources import (
    DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS,
    DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS,
    ConfiguredWorkSource,
    WorkSourceFields,
    WorkSourceId,
)
from winter_fleet.hub.forge.budget import ForgeBudgets
from winter_fleet.hub.forge.rates import rate_dialect
from winter_fleet.hub.work_sources.held_reads import HeldReads
from winter_fleet.hub.work_sources.internal.client import WorkSourceClient
from winter_fleet.hub.work_sources.internal.factory import WorkSourceEntry

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_FORGE = ConfiguredForge(
    forge_id=ForgeId("frg_github"),
    slug="github",
    name="GitHub",
    kind="github",
    fields=ForgeFields("http://forge", None),
    revision=1,
    created_at=_NOW,
    created_by="op",
)
_CREDENTIAL = ConfiguredCredential(
    credential_id=CredentialId("cred_gh"),
    fields=CredentialFields(
        slug="gh", name="gh", forge_id=_FORGE.forge_id, binding="github.token", secret_name="tok", settings={}
    ),
    authority="secret/tok",
    revision=1,
    created_at=_NOW,
    created_by="op",
)


class _Records:
    """The one forge and one credential the source names."""

    def get(self, key: str) -> Any:
        held: dict[str, object] = {_FORGE.forge_id: _FORGE, _CREDENTIAL.credential_id: _CREDENTIAL}
        return held.get(key)


class _Authorization:
    auth = httpx2.Auth()
    authority = "secret/tok"


class _Authorizations:
    def authorization(self, credential: ResolvedCredential) -> _Authorization:
        return _Authorization()


def _record(**reads: Any) -> ConfiguredWorkSource:
    fields = WorkSourceFields(
        "github", "acme/widget", _FORGE.forge_id, False, credential_id=_CREDENTIAL.credential_id, **reads
    )
    return ConfiguredWorkSource(WorkSourceId("wsrc_w"), "widget", "widget", fields, 1, _NOW, "op")


def _forge(timeouts: list[float]) -> httpx2.MockTransport:
    def answer(request: httpx2.Request) -> httpx2.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        return httpx2.Response(200, json={"data": {"repository": {"i1": {"title": "t", "body": "b"}}}})

    return httpx2.MockTransport(answer)


def _reads(record: ConfiguredWorkSource, advances: Mapping[str, timedelta]) -> tuple[list[float], list[str]]:
    """The timeouts the forge saw, and, per named clock advance, whether the next read was ``held`` or ``fetched``."""
    clock = FixedClock(_NOW)
    timeouts: list[float] = []
    records = _Records()
    built = WorkSourceEntry.built(
        record,
        forges=cast(IReadForgeRepository, records),
        credentials=cast(IReadCredentialRepository, records),
        authorizations=_Authorizations(),
        budgets=ForgeBudgets(clock=clock, dialects=rate_dialect, reserve_for=lambda _: DEFAULT_RATE_RESERVE),
        hold=HeldReads(clock),
        client=WorkSourceClient(transport=_forge(timeouts)),
    )
    pointer = WorkRef(source=record.work_source_id, ref="1")
    built.source.fetch(pointer)
    outcomes: list[str] = []
    for advance in advances.values():
        clock.advance(advance)
        seen = len(timeouts)
        built.source.fetch(pointer)
        outcomes.append("held" if len(timeouts) == seen else "fetched")
    return timeouts, outcomes


def test_a_record_s_hold_and_timeout_reach_its_built_adapter_and_binding() -> None:
    timeouts, outcomes = _reads(
        _record(held_for_seconds=60, timeout_seconds=2.5),
        {"inside": timedelta(seconds=59), "past": timedelta(seconds=1)},
    )
    assert outcomes == ["held", "fetched"]
    assert timeouts == [2.5, 2.5]


def test_a_record_setting_neither_reads_both_defaults() -> None:
    held = timedelta(seconds=DEFAULT_WORK_SOURCE_HELD_FOR_SECONDS)
    timeouts, outcomes = _reads(_record(), {"inside": held - timedelta(seconds=1), "past": timedelta(seconds=1)})
    assert outcomes == ["held", "fetched"]
    assert timeouts == [DEFAULT_WORK_SOURCE_TIMEOUT_SECONDS] * 2


def test_a_record_holding_nothing_fetches_every_read() -> None:
    _, outcomes = _reads(_record(held_for_seconds=0), {"again": timedelta(0)})
    assert outcomes == ["fetched"]
