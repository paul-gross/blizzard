"""Per-kind turn recognition — pure over turn objects, no store
or sweep (``bzh:domain-core``).

An extractor recognizes calls per *dialect*, keyed on the segment's own
``normalizer_version``; an unknown dialect derives zero events rather than
guessing. Adding a kind is registering a new extractor."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.observability.analytics.dialects import DIALECTS
from winter_fleet.hub.domain.observability.analytics.events import (
    KIND_AGENT_SPAWN,
    KIND_FILE_READ,
    KIND_SKILL_INVOCATION,
)
from winter_fleet.hub.domain.observability.transcripts import TranscriptTurn

#: Bumped when recognition changes — the sweep re-derives history, leaving earlier rows untouched.
EXTRACTOR_VERSION = "blizzard-analytics/5"


def read_version(named: str | None) -> str:
    """The extractor version a read covers: the one it names, else the current one — a read
    never mixes versions, which would double-count an occurrence."""
    return named or EXTRACTOR_VERSION


@domain_model
@dataclass(frozen=True)
class ExtractedEvent:
    """One recognized occurrence, still payload-shaped as a plain mapping and carrying no
    node-step context. ``subject``/``tool`` are the projection its extractor supplies;
    ``subject`` is ``None`` for a kind with no natural one."""

    kind: str
    turn_path: str
    occurrence: int
    payload: dict[str, object]
    subject: str | None
    tool: str | None
    depth: int
    agent_type: str | None
    occurred_at: datetime | None


class ITurnEventExtractor(Protocol):
    """One kind's recognizer. ``kind`` is a class-level constant. :meth:`recognize`
    returns every payload this turn mints, ``[]`` for none — including gating on which
    tool name this turn's own dialect uses, since that can vary by dialect;
    :meth:`subject` reads that payload's own subject."""

    kind: str

    def recognize(self, turn: TranscriptTurn, *, normalizer_version: str) -> list[dict[str, object]]: ...

    def subject(self, payload: dict[str, object]) -> str | None:
        """This kind's subject within one of :meth:`recognize`'s own payloads —
        ``None`` for a kind with no natural one."""
        ...


def _resolve_call(turn: TranscriptTurn, *, normalizer_version: str, kind: str) -> tuple[str, str] | None:
    """This turn's own ``(tool_name, argument_value)`` for ``kind``, per the dialect
    named by ``normalizer_version`` — ``None`` when the turn doesn't match at all. The
    one recognition rule every extractor below shares; only the payload each builds
    from the resolved pair differs."""
    entry = DIALECTS.get(normalizer_version, {}).get(kind)
    if entry is None:
        return None
    if turn.kind != "tool" or turn.tool is None or turn.tool.name != entry.tool_name:
        return None
    value = turn.tool.input.get(entry.argument_key)
    if not isinstance(value, str) or not value:
        return None
    return turn.tool.name, value


class FileReadExtractor:
    """A file-read call naming a concrete path it read — a pattern search
    (``Grep``/``Glob``) is a different act and is not one; which tool name and argument
    key count as a file read is resolved per dialect, not fixed here."""

    kind = KIND_FILE_READ

    def subject(self, payload: dict[str, object]) -> str | None:
        path = payload.get("path")
        return path if isinstance(path, str) else None

    def recognize(self, turn: TranscriptTurn, *, normalizer_version: str) -> list[dict[str, object]]:
        resolved = _resolve_call(turn, normalizer_version=normalizer_version, kind=self.kind)
        if resolved is None:
            return []
        tool_name, path = resolved
        return [{"tool_name": tool_name, "path": path}]


class SkillInvocationExtractor:
    """A skill-invocation call naming which skill it invoked — which tool name and
    argument key count as one is resolved per dialect, not fixed here."""

    kind = KIND_SKILL_INVOCATION

    def subject(self, payload: dict[str, object]) -> str | None:
        skill_name = payload.get("skill_name")
        return skill_name if isinstance(skill_name, str) else None

    def recognize(self, turn: TranscriptTurn, *, normalizer_version: str) -> list[dict[str, object]]:
        resolved = _resolve_call(turn, normalizer_version=normalizer_version, kind=self.kind)
        if resolved is None:
            return []
        _, skill_name = resolved
        return [{"skill_name": skill_name}]


class AgentSpawnExtractor:
    """A subagent-spawn call naming the subagent type it spawned — which tool name that
    is comes from the turn's own dialect (:data:`~winter_fleet.hub.domain.observability.analytics.dialects.DIALECTS`),
    since it is not the same across every harness."""

    kind = KIND_AGENT_SPAWN

    def subject(self, payload: dict[str, object]) -> str | None:
        agent_type = payload.get("agent_type")
        return agent_type if isinstance(agent_type, str) else None

    def recognize(self, turn: TranscriptTurn, *, normalizer_version: str) -> list[dict[str, object]]:
        resolved = _resolve_call(turn, normalizer_version=normalizer_version, kind=self.kind)
        if resolved is None:
            return []
        _, agent_type = resolved
        return [{"agent_type": agent_type}]


def shipped_extractors() -> tuple[ITurnEventExtractor, ...]:
    """The registered set this build derives — appending a new extractor here is the
    whole of "adding a kind." The observability area registers it once, as the hub's
    :class:`TurnEventExtractors`."""
    return (
        FileReadExtractor(),
        SkillInvocationExtractor(),
        AgentSpawnExtractor(),
    )


class TurnEventExtractors(tuple[ITurnEventExtractor, ...]):
    """The extractor set a build derives transcript events with: a sequence of its own type, so the set is keyed apart
    from any single extractor."""

    __slots__ = ()


def _parse_occurred_at(raw: str | None) -> datetime | None:
    """An offset-less stamp is coerced to UTC rather than left naive
    (``bzh:utc-instants``); an unparseable or absent one is honestly untimed."""
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def extract_events(
    turns: list[TranscriptTurn],
    *,
    normalizer_version: str,
    extractors: Sequence[ITurnEventExtractor],
) -> list[ExtractedEvent]:
    """Every extractor's recognized events across ``turns`` and every nested sidechain:
    depth 0 at the main lane, incrementing once per sidechain nesting level;
    ``agent_type`` is the **nearest-enclosing** sidechain's own — never inherited past an
    unresolved link, which carries depth with no agent type rather than borrowing an
    ancestor's."""
    return _walk(
        turns, normalizer_version=normalizer_version, extractors=extractors, depth=0, agent_type=None, path_prefix=""
    )


def _walk(
    turns: list[TranscriptTurn],
    *,
    normalizer_version: str,
    extractors: Sequence[ITurnEventExtractor],
    depth: int,
    agent_type: str | None,
    path_prefix: str,
) -> list[ExtractedEvent]:
    events: list[ExtractedEvent] = []
    for i, turn in enumerate(turns):
        turn_path = str(i) if not path_prefix else f"{path_prefix}.{i}"
        for extractor in extractors:
            for occurrence, payload in enumerate(extractor.recognize(turn, normalizer_version=normalizer_version)):
                events.append(
                    ExtractedEvent(
                        kind=extractor.kind,
                        turn_path=turn_path,
                        occurrence=occurrence,
                        payload=payload,
                        subject=extractor.subject(payload),
                        tool=turn.tool.name if turn.tool is not None else None,
                        depth=depth,
                        agent_type=agent_type,
                        occurred_at=_parse_occurred_at(turn.timestamp),
                    )
                )
        if turn.sidechain is not None:
            events.extend(
                _walk(
                    turn.sidechain.turns,
                    normalizer_version=normalizer_version,
                    extractors=extractors,
                    depth=depth + 1,
                    agent_type=turn.sidechain.agent_type,
                    path_prefix=turn_path,
                )
            )
    return events
