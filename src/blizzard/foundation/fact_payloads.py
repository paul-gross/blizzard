"""The values shared by fact producers and consumers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BeforeValidator, Field, FiniteFloat, PlainValidator, Strict

from blizzard.foundation.roles import domain_model
from blizzard.foundation.untyped import as_list, as_table
from blizzard.foundation.usage_windows import UsageWindowEntry, admit_usage_window


class _AdmittedWindows(list[UsageWindowEntry]):
    """Carry admission diagnostics to intake without adding fields to the wire."""

    dropped: tuple[str, ...] = ()


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _windows(value: object) -> list[UsageWindowEntry]:
    windows = _AdmittedWindows()
    entries = as_list(value)
    if entries is None:
        windows.dropped = ("not a list",)
        return windows
    dropped: list[str] = []
    for entry in entries:
        admitted = admit_usage_window(entry)
        if isinstance(admitted, str):
            dropped.append(admitted)
            continue
        windows.append(admitted.stored)
    windows.dropped = tuple(dropped)
    return windows


# PostgreSQL INTEGER is the narrower of the two stores' signed integer columns.
StoredFactInteger = Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]
_PayloadInteger = Annotated[StoredFactInteger, Strict()]
_OptionalString = Annotated[str | None, BeforeValidator(_optional_string)]


@domain_model
@dataclass(frozen=True, kw_only=True)
class LeaseMinted:
    chunk_id: str
    epoch: _PayloadInteger
    lease_id: str | None = None
    route_token: str | None = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class EscalationRecorded:
    chunk_id: str
    epoch: _PayloadInteger
    lease_id: str | None = None
    takeover_command: str = ""
    wrapped_takeover_command: str = ""
    cause: str | None = None
    detail: str | None = None
    route_token: str | None = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class QuestionAskedFactPayload:
    question_id: str
    chunk_id: str
    node_id: str | None = None
    session_id: str | None = None
    harness_id: str | None = None
    epoch: _PayloadInteger
    lease_id: str | None = None
    question: str
    options: list[str] = field(default_factory=list[str])
    asked_at: _OptionalString = None
    route_token: str | None = None


FencedPayload = LeaseMinted | EscalationRecorded | QuestionAskedFactPayload


@domain_model
@dataclass(frozen=True, kw_only=True)
class AnswerDelivered:
    chunk_id: str
    question_id: str


@domain_model
@dataclass(frozen=True, kw_only=True)
class RequeueNoted:
    chunk_id: str
    note: str | None = None
    at: _OptionalString = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class PauseReported:
    by: str = "operator"
    at: _OptionalString = None
    reason: str | None = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class UsageRecorded:
    chunk_id: str
    node_id: str
    epoch: _PayloadInteger
    kind: str
    model: str
    harness_id: str | None = None
    harness_version: str | None = None
    effort: str | None = None
    input_tokens: _PayloadInteger
    output_tokens: _PayloadInteger
    cache_read_tokens: _PayloadInteger
    cache_create_tokens: _PayloadInteger
    cost_usd: FiniteFloat | None = None
    estimated_cost_usd: FiniteFloat | None = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class EventRecorded:
    severity: str
    kind: str
    chunk_id: str | None = None
    lease_id: str | None = None
    node_name: str | None = None
    message: str = ""
    detail: Annotated[dict[str, object] | None, BeforeValidator(as_table)] = None


@domain_model
@dataclass(frozen=True, kw_only=True)
class UsageSampled:
    slug: str | None = None
    name: str | None = None
    sampled_at: _OptionalString = None
    windows: Annotated[
        list[UsageWindowEntry], PlainValidator(_windows, json_schema_input_type=list[UsageWindowEntry])
    ] = field(default_factory=list[UsageWindowEntry])
    fingerprint: _OptionalString = None

    @property
    def dropped_windows(self) -> tuple[str, ...]:
        return self._dropped_windows()

    def _dropped_windows(self) -> tuple[str, ...]:
        return self.windows.dropped if isinstance(self.windows, _AdmittedWindows) else ()


@domain_model
@dataclass(frozen=True, kw_only=True)
class UsageMissed:
    slug: str | None = None
    name: str | None = None
    missed_at: _OptionalString = None
    reason: str | None = None


type FactPayload = (
    FencedPayload
    | AnswerDelivered
    | RequeueNoted
    | PauseReported
    | UsageRecorded
    | EventRecorded
    | UsageSampled
    | UsageMissed
)
