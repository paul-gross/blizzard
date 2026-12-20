"""Identity-based forward admission for OpenCode messages and parts.

The cursor has no array offset.  It remembers stable ``(message_id, part_id)`` identities and the
last fingerprint admitted for each one, so a pending tool state can be patched by its later
completed state while compaction can remove retained history without moving the cursor backward.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from winter_fleet.foundation.roles import adapter_model, domain_model
from winter_fleet.runner.harness.json_value import JsonValue, decode_json
from winter_fleet.runner.harness.opencode.shapes import OpenCodeSessionExport

CURSOR_VERSION = 1


class CursorError(ValueError):
    """A cursor token is malformed or contains an unsupported required shape."""


@domain_model
@dataclass(frozen=True)
class MessagePartIdentity:
    """The stable identity used for forward admission."""

    message_id: str
    part_id: str | None

    def __post_init__(self) -> None:
        if not self.message_id:
            raise CursorError("message identity must be non-empty")
        if self.part_id == "":
            raise CursorError("part identity must be non-empty when present")


@adapter_model
@dataclass(frozen=True)
class MessagePartRevision:
    """One identity and its current shape, ready for admission."""

    identity: MessagePartIdentity
    payload: JsonValue | Mapping[str, JsonValue]
    fingerprint: str

    @classmethod
    def of(
        cls,
        message_id: str,
        part_id: str | None,
        payload: JsonValue | Mapping[str, JsonValue],
    ) -> MessagePartRevision:
        return cls(MessagePartIdentity(message_id, part_id), payload, _fingerprint(payload))


@domain_model
@dataclass(frozen=True)
class CursorMark:
    """The opaque cursor's remembered identity and latest admitted revision."""

    identity: MessagePartIdentity
    fingerprint: str


@adapter_model
@dataclass(frozen=True)
class CursorAdmission:
    """A record admitted as genuinely new or as a state update to a known identity."""

    record: MessagePartRevision
    kind: Literal["new", "updated"]


@adapter_model
@dataclass(frozen=True)
class CursorRead:
    """The forward delta and the cursor to persist for the next read."""

    admissions: tuple[CursorAdmission, ...]
    cursor: MessagePartCursor

    @property
    def records(self) -> tuple[MessagePartRevision, ...]:
        """The admitted records in current export order."""

        return tuple(admission.record for admission in self.admissions)


@domain_model
@dataclass(frozen=True)
class MessagePartCursor:
    """An opaque, identity-based cursor with deterministic JSON serialization."""

    marks: tuple[CursorMark, ...] = ()

    def __post_init__(self) -> None:
        identities: set[MessagePartIdentity] = set()
        for mark in self.marks:
            if not mark.fingerprint:
                raise CursorError("cursor mark fingerprint must be non-empty")
            if mark.identity in identities:
                raise CursorError(f"cursor contains duplicate identity {mark.identity!r}")
            identities.add(mark.identity)

    @classmethod
    def start(cls) -> MessagePartCursor:
        return cls()

    @classmethod
    def from_token(cls, token: str | None) -> MessagePartCursor:
        """Decode a token minted by this module; malformed tokens fail explicitly."""

        if token is None:
            return cls.start()
        try:
            decoded = decode_json(token)
        except json.JSONDecodeError as exc:
            raise CursorError("cursor token is not valid JSON") from exc
        if not isinstance(decoded, dict):
            raise CursorError("cursor token must be an object")
        if decoded.get("version") != CURSOR_VERSION:
            raise CursorError(f"unsupported cursor version: {decoded.get('version')!r}")
        seen = decoded.get("seen")
        if not isinstance(seen, list):
            raise CursorError("cursor token 'seen' must be an array")
        marks: list[CursorMark] = []
        for index, raw_mark in enumerate(seen):
            if not isinstance(raw_mark, dict):
                raise CursorError(f"cursor token seen[{index}] must be an object")
            message_id = raw_mark.get("message_id")
            part_id = raw_mark.get("part_id")
            fingerprint = raw_mark.get("fingerprint")
            if not isinstance(message_id, str) or not message_id:
                raise CursorError(f"cursor token seen[{index}].message_id must be a non-empty string")
            if part_id is not None and (not isinstance(part_id, str) or not part_id):
                raise CursorError(f"cursor token seen[{index}].part_id must be a non-empty string or null")
            if not isinstance(fingerprint, str) or not fingerprint:
                raise CursorError(f"cursor token seen[{index}].fingerprint must be a non-empty string")
            marks.append(CursorMark(MessagePartIdentity(message_id, part_id), fingerprint))
        return cls(tuple(marks))

    @property
    def token(self) -> str:
        """The persisted opaque token; it names identities, never array positions."""

        return json.dumps(
            {
                "version": CURSOR_VERSION,
                "seen": [
                    {
                        "message_id": mark.identity.message_id,
                        "part_id": mark.identity.part_id,
                        "fingerprint": mark.fingerprint,
                    }
                    for mark in self.marks
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    def admit(self, records: Iterable[MessagePartRevision]) -> CursorRead:
        """Admit new identities and changed revisions, preserving current order; repeated
        identities inside one export collapse to their last state. A mark absent
        from the current export is dropped only when this export ALSO carries a
        ``compaction`` part — real proof of pruning, since absence alone is indistinguishable
        from a transient read race and would silently re-admit retained history as "new"."""

        current: dict[MessagePartIdentity, MessagePartRevision] = {}
        for record in records:
            current[record.identity] = record

        marks = {mark.identity: mark for mark in self.marks}
        admissions: list[CursorAdmission] = []
        for record in current.values():
            previous = marks.get(record.identity)
            if previous is None:
                marks[record.identity] = CursorMark(record.identity, record.fingerprint)
                admissions.append(CursorAdmission(record, "new"))
            elif previous.fingerprint != record.fingerprint:
                marks[record.identity] = CursorMark(record.identity, record.fingerprint)
                admissions.append(CursorAdmission(record, "updated"))

        if any(_is_compaction_record(record) for record in current.values()):
            marks = {identity: mark for identity, mark in marks.items() if identity in current}

        ordered_marks = tuple(marks.values())
        return CursorRead(tuple(admissions), MessagePartCursor(ordered_marks))


def records_for_export(export: OpenCodeSessionExport) -> tuple[MessagePartRevision, ...]:
    """Flatten a parsed export into message/part identity records in stable source order."""

    records: list[MessagePartRevision] = []
    for message in export.messages:
        if not message.parts:
            records.append(MessagePartRevision.of(message.info.id, None, message.raw))
            continue
        for part in message.parts:
            records.append(MessagePartRevision.of(message.info.id, part.id, part.raw))
    return tuple(records)


def _is_compaction_record(record: MessagePartRevision) -> bool:
    """Whether ``record`` is a ``type: "compaction"`` part — the one signal ``admit`` trusts
    as proof that this tick's export reflects genuinely pruned history, never inferred from a
    record's own age or size."""
    return isinstance(record.payload, Mapping) and record.payload.get("type") == "compaction"


def _fingerprint(value: JsonValue | Mapping[str, JsonValue]) -> str:
    try:
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        canonical = repr(value)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "CURSOR_VERSION",
    "CursorAdmission",
    "CursorError",
    "CursorMark",
    "CursorRead",
    "MessagePartCursor",
    "MessagePartIdentity",
    "MessagePartRevision",
    "records_for_export",
]
