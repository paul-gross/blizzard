"""Sentinel files and the settings resolved from them."""

from __future__ import annotations

import pytest

from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.graph.model import SESSION_KNOWN_KEYS, SessionDecl
from winter_fleet.hub.domain.sentinels.definition import SentinelDefinition, parse, render

_REQUIRED: dict[str, object] = {
    "name": "gardener",
    "lifetime_scope": "project",
    "acts_as": "gardener",
    "wake": ["question.asked"],
    "session": {},
    "instructions": "Review the garden.",
}
_SESSION: dict[str, object] = {
    "model": ["blizzard:advanced"],
    "effort": "high",
    "harnesses": ["claude-code"],
    "rotate": {"max_context_tokens": 120000},
    "compaction_window": "100000",
}


def test_independent_faults_include_session_and_unknown_key() -> None:
    faults = parse({**_REQUIRED, "unexpected": True, "session": {"rotate": {"typo": 1}}, "wake": [{"every": "0m"}]})
    assert isinstance(faults, list)
    assert sorted(f.path for f in faults) == ["session.rotate.typo", "unexpected", "wake[0].every"]


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"instructions": "First: check  \n\nThen report.\n"},
        {"instructions": "Run:\n\tmake test\n"},
        {
            "session": _SESSION,
            "wake": ["chunk.delivered", {"every": "1h"}],
            "event_time_limit": "24h",
            "spend_limit_usd_per_day": 10.5,
        },
    ],
)
def test_round_trip(extra: dict[str, object]) -> None:
    doc = {**_REQUIRED, **extra}
    definition = parse(doc)
    assert isinstance(definition, SentinelDefinition)
    text = render(definition)
    assert "instructions: |" in text
    decoded = YAML_CODEC.decode(text.encode())
    assert decoded.keys() == doc.keys()
    assert decoded["session"] == doc["session"]
    assert parse(decoded) == definition


@pytest.mark.parametrize(
    ("escaped", "literal"),
    [(rb'"First\NSecond"', False), (rb'"Bonjour\_!  \nContinue.\n"', True)],
)
def test_escaped_instruction_whitespace_survives_rendering(escaped: bytes, literal: bool) -> None:
    instructions = YAML_CODEC.decode(b"instructions: " + escaped)
    definition = parse({**_REQUIRED, **instructions})
    assert isinstance(definition, SentinelDefinition)
    text = render(definition)
    assert ("instructions: |" in text) is literal
    assert parse(YAML_CODEC.decode(text.encode())) == definition


@pytest.mark.parametrize("key", sorted(SESSION_KNOWN_KEYS))
def test_session_matches_graph(key: str) -> None:
    raw = {key: _SESSION[key]}
    definition = parse({**_REQUIRED, "session": raw})
    assert isinstance(definition, SentinelDefinition)
    assert definition.session == SessionDecl.of("gardener", raw)
    assert YAML_CODEC.decode(render(definition).encode())["session"] == raw


@pytest.mark.parametrize("raw", [{}, {"rotate": {"max_invocations": 3}}, _SESSION])
def test_defaults_only_apply_to_effective_settings(raw: dict[str, object]) -> None:
    definition = parse({**_REQUIRED, "session": raw})
    assert isinstance(definition, SentinelDefinition)
    effective = definition.effective_session()
    assert effective.rotate is not None
    assert effective.rotate.max_context_tokens == (120000 if raw == _SESSION else 250000)
    assert effective.rotate.max_invocations == (3 if raw and raw != _SESSION else None)
    assert effective.compaction_window == raw.get("compaction_window", "auto")
    assert definition.effective_event_time_limit().minutes == 30
    assert YAML_CODEC.decode(render(definition).encode()) == {**_REQUIRED, "session": raw}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("name", "reports"),
        ("name", "new"),
        ("name", "conversations"),
        ("name", "bad slug"),
        ("name", "garden--watch"),
        ("lifetime_scope", "runner"),
        ("wake", []),
        ("wake", ["unknown"]),
        ("wake", ["gate.opened", "gate.opened"]),
        ("wake", [{"every": "1d"}, {"every": "2d"}]),
        ("wake", [{"every": "1m", "extra": True}]),
        ("event_time_limit", "1441m"),
        ("spend_limit_usd_per_day", True),
        ("session", {"unknown": 1}),
    ],
)
def test_invalid_field(key: str, value: object) -> None:
    faults = parse({**_REQUIRED, key: value})
    assert isinstance(faults, list)
    assert len(faults) == 1
    assert faults[0].path.startswith(key)
