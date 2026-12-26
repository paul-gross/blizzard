"""The platform attributes both daemons stamp, and the helpers that stamp them on the request's span.

Contract: ``blizzard-product:/delivered/tracing/platform-spans/spec/instrumentation.md`` §Attributes."""

from __future__ import annotations

from typing import Literal

from opentelemetry import trace

from winter_fleet.foundation.trace_spans import Attributes

CALLER = "blizzard.caller"
#: The name of the automation identity a caller acts as; absent for a caller acting as none.
AUTOMATION_IDENTITY = "blizzard.automation_identity"
#: The verb a request's access check judged, and whether the check allowed it.
VERB = "blizzard.verb"
ALLOWED = "blizzard.allowed"
#: The id of the tenant a request acts in, and that tenant's name.
TENANT = "blizzard.tenant"
TENANT_NAME = "blizzard.tenant_name"

#: Who a verified credential names; stamped only where the credential is verified.
Caller = Literal["runner", "board", "operator", "worker"]


def annotate(attributes: Attributes) -> None:
    """Set ``attributes`` on the current span; a no-op when none is recording."""
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attributes(dict(attributes))


def annotate_caller(caller: Caller, *, automation_identity: str | None = None) -> None:
    annotate({CALLER: caller})
    if automation_identity is not None:
        annotate({AUTOMATION_IDENTITY: automation_identity})


def annotate_access(*, allowed: bool, verb: str | None = None) -> None:
    """What the access check decided; with no ``verb``, one already on the span stands."""
    annotate({ALLOWED: allowed} if verb is None else {VERB: verb, ALLOWED: allowed})


def annotate_tenant(tenant: str, name: str) -> None:
    annotate({TENANT: tenant, TENANT_NAME: name})
