"""Parse and render an authored sentinel definition."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from typing import TypeGuard

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.documents import YAML_CODEC, LiteralBlock
from winter_fleet.hub.domain.cadence.model import Spacing
from winter_fleet.hub.domain.graph.model import GraphParseError, RotatePolicy, SessionDecl
from winter_fleet.hub.domain.kernel.slugs import Slug

_EVENTS = frozenset(
    {
        "garden.proposal.raised",
        "chunk.awaiting-promotion",
        "chunk.escalated",
        "question.asked",
        "gate.opened",
        "chunk.delivered",
    }
)


@domain_model
@dataclass(frozen=True)
class DefinitionFault:
    path: str
    message: str


@domain_model
@dataclass(frozen=True)
class SentinelDefinition:
    name: str
    lifetime_scope: str
    acts_as: str
    wake: tuple[str | Spacing, ...]
    session: SessionDecl
    instructions: str
    event_time_limit: Spacing | None = None
    spend_limit_usd_per_day: int | float | None = None

    def effective_session(self) -> SessionDecl:
        rotate = self.session.rotate or RotatePolicy()
        if rotate.max_context_tokens is None:
            rotate = replace(rotate, max_context_tokens=250_000)
        window = self.session.compaction_window
        return replace(self.session, rotate=rotate, compaction_window="auto" if window is None else window)

    def effective_event_time_limit(self) -> Spacing:
        return self.event_time_limit or Spacing.parse("30m")


def _spacing(raw: object, path: str, faults: list[DefinitionFault]) -> Spacing | None:
    if isinstance(raw, str):
        try:
            return Spacing.parse(raw)
        except ValueError as exc:
            faults.append(DefinitionFault(path, str(exc)))
    else:
        faults.append(DefinitionFault(path, "expected a duration in m, h or d"))
    return None


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_mapping(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _wakes(raw: object, faults: list[DefinitionFault]) -> tuple[str | Spacing, ...]:
    if not _is_list(raw) or not raw:
        faults.append(DefinitionFault("wake", "expected at least one wake"))
        return ()
    result: list[str | Spacing] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        path = f"wake[{index}]"
        if isinstance(item, str) and item in _EVENTS:
            key = item
            result.append(item)
        elif _is_mapping(item):
            for extra in item.keys() - {"every"}:
                faults.append(DefinitionFault(f"{path}.{extra}", "unknown key"))
            key = "every"
            path += ".every"
            spacing = _spacing(item.get(key), path, faults)
            if spacing is not None:
                result.append(spacing)
        else:
            faults.append(DefinitionFault(path, "expected a known event or an every mapping"))
            continue
        if key in seen:
            faults.append(DefinitionFault(path, "duplicate wake"))
        seen.add(key)
    return tuple(result)


def parse(doc: Mapping[str, object]) -> SentinelDefinition | list[DefinitionFault]:
    """Collect independent faults, retaining the graph parser's first error for session."""
    known = {field.name for field in fields(SentinelDefinition)}
    faults = [DefinitionFault(str(key), "unknown key") for key in doc if key not in known]

    def required(key: str) -> str:
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            return value
        faults.append(DefinitionFault(key, "expected nonempty text"))
        return ""

    name = required("name")
    if name and (Slug.of(name) is None or name in {"reports", "conversations", "new"}):
        faults.append(DefinitionFault("name", "expected a non-reserved slug"))
    scope = required("lifetime_scope")
    if scope and scope not in {"tenant", "project"}:
        faults.append(DefinitionFault("lifetime_scope", "expected tenant or project"))
    identity = required("acts_as")
    instructions = required("instructions")
    wake = _wakes(doc.get("wake"), faults)
    limit = None
    if "event_time_limit" in doc:
        limit = _spacing(doc["event_time_limit"], "event_time_limit", faults)
        if limit and limit.minutes > 1440:
            faults.append(DefinitionFault("event_time_limit", "must not exceed 24h"))
    spend = doc.get("spend_limit_usd_per_day")
    if "spend_limit_usd_per_day" in doc and (
        not isinstance(spend, (int, float))
        or isinstance(spend, bool)
        or spend <= 0
        or (isinstance(spend, float) and not math.isfinite(spend))
    ):
        faults.append(DefinitionFault("spend_limit_usd_per_day", "expected a positive amount"))
        spend = None
    try:
        session = SessionDecl.of(name, doc.get("session"))
    except GraphParseError as exc:
        faults.append(DefinitionFault(f"session.{exc.path}" if exc.path else "session", str(exc)))
        return faults
    if faults:
        return faults
    assert spend is None or isinstance(spend, (int, float))
    return SentinelDefinition(name, scope, identity, wake, session, instructions, limit, spend)


def render(d: SentinelDefinition) -> str:
    session = {k: v for k, v in asdict(d.session).items() if k != "name" and v is not None and v != []}
    if d.session.rotate is not None:
        session["rotate"] = {k: v for k, v in asdict(d.session.rotate).items() if v is not None}
    doc: dict[str, object] = {
        "name": d.name,
        "lifetime_scope": d.lifetime_scope,
        "acts_as": d.acts_as,
        "wake": [item if isinstance(item, str) else {"every": f"{item.minutes}m"} for item in d.wake],
        "session": session,
    }
    if d.event_time_limit is not None:
        doc["event_time_limit"] = f"{d.event_time_limit.minutes}m"
    if d.spend_limit_usd_per_day is not None:
        doc["spend_limit_usd_per_day"] = d.spend_limit_usd_per_day
    doc["instructions"] = LiteralBlock(d.instructions)
    return YAML_CODEC.encode(doc).decode()
