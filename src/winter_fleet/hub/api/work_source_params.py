"""The work source a call names.

A work source a call names — a path segment or ``?source=`` — is its id or its slug, resolved here to the source
within the call's tenant; nothing past the edge holds a slug. A slug the source left still resolves to it, served
without a redirect; a display name never resolves. ``hub`` always names the built-in source, which has no record. An
unresolved source answers ``404`` on a path and ``422`` in a query."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse

from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.access import Access, RequestAccess
from winter_fleet.hub.api.auth_session import RequestTenant
from winter_fleet.hub.api.narrowed import TranscriptsRead, Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.config.work_sources import (
    BuiltInWorkSource,
    ConfiguredWorkSource,
    IReadWorkSourceRepository,
    is_built_in,
    require_configurable,
)
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.scopes.narrowed import NarrowedReads

#: The validation ``type`` of a ``422`` naming a work source the tenant does not hold.
UNKNOWN_WORK_SOURCE = "unknown_work_source"

#: The tenant's stored work sources.
_SourceRecords = FromDishka[IReadWorkSourceRepository]


def _unknown(value: str) -> str:
    return f"unknown work source {value!r}"


def source_key(value: str, source_records: IReadWorkSourceRepository) -> str | None:
    """The key ``value`` names — ``hub`` for the built-in source, else the id of the configured source it names by id,
    slug or former slug — or ``None`` when it names none."""
    if is_built_in(value):
        return RESERVED_HUB_SOURCE_NAME
    found = source_records.resolve(value)
    return None if found is None else found.work_source_id


@inject_sync
def path_source_key(source: str, _tenant: RequestTenant, source_records: _SourceRecords) -> str:
    """The key the ``{source}`` path segment names (:func:`source_key`); ``404`` when it names none."""
    key = source_key(source, source_records)
    if key is None:
        raise _not_found(source)
    return key


def _not_found(value: str) -> ProblemHTTPException:
    return ProblemHTTPException(partial(problems_admin.work_source_not_found_problem, _unknown(value)))


PathSourceKey = Annotated[str, Depends(path_source_key)]


def viewed_source_key(source: str, access: RequestAccess, reads: Viewed) -> str:
    """The key a view's ``{source}`` names, ``hub`` or a source a project the caller views links; ``404`` when it names
    none of them."""
    return RESERVED_HUB_SOURCE_NAME if is_built_in(source) else viewed_work_source(source, access, reads).work_source_id


ViewedSourceKey = Annotated[str, Depends(viewed_source_key)]


def viewed_work_source(value: str, access: Access, reads: NarrowedReads) -> ConfiguredWorkSource:
    """The configured source ``value`` names, among those a project the caller views links; ``404`` when it names none
    of them."""
    found = reads.work_sources.resolve(value)
    if found is None:
        refusal = _not_found(value)
        raise access.refusing(refusal) if reads.work_sources.hides(value) else refusal
    return found


def resolved_work_source(value: str, source_records: IReadWorkSourceRepository) -> ConfiguredWorkSource:
    """The configured source ``value`` names, by id, slug or former slug; ``404`` when it names none."""
    found = source_records.resolve(value)
    if found is None:
        raise _not_found(value)
    return found


def configurable_work_source(value: str, source_records: IReadWorkSourceRepository) -> ConfiguredWorkSource:
    """The configured source a write names, by id, slug or former slug; the built-in ``hub``, which is never written,
    is refused ``409`` by :func:`refuse_built_in_work_source`, and ``404`` when it names none."""
    require_configurable(value)
    return resolved_work_source(value, source_records)


@inject_sync
def path_work_source(source: str, _tenant: RequestTenant, source_records: _SourceRecords) -> ConfiguredWorkSource:
    """The configured source a write's ``{source}`` path segment names (:func:`configurable_work_source`)."""
    return configurable_work_source(source, source_records)


def refuse_built_in_work_source(request: Request, exc: Exception) -> JSONResponse:
    """Answer a write on the built-in ``hub`` work source: ``409``."""
    assert isinstance(exc, BuiltInWorkSource)
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})


PathWorkSource = Annotated[ConfiguredWorkSource, Depends(path_work_source)]


def transcripts_query_source(access: RequestAccess, reads: TranscriptsRead, source: str | None = None) -> str | None:
    """The key ``?source=`` narrows a read of transcripts to — ``None`` when the query names none; ``422`` when it names
    no source, or one no project the caller reads transcripts in links, so the two answer alike."""
    if source is None:
        return None
    if is_built_in(source):
        return RESERVED_HUB_SOURCE_NAME
    found = reads.work_sources.resolve(source)
    if found is None:
        refusal = ProblemHTTPException(partial(problems_admin.unknown_query_work_source_problem, source))
        raise access.refusing(refusal) if reads.work_sources.hides(source) else refusal
    return found.work_source_id


TranscriptsQuerySource = Annotated[str | None, Depends(transcripts_query_source)]
