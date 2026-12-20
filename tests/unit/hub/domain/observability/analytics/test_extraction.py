"""Per-kind turn extraction: main-lane recognition, sidechain depth/agent-type
attribution, and the dialect vocabulary's unknown-dialect fallback."""

from __future__ import annotations

import pytest

from winter_fleet.hub.domain.observability.analytics.events import (
    KIND_AGENT_SPAWN,
    KIND_FILE_READ,
    KIND_SKILL_INVOCATION,
)
from winter_fleet.hub.domain.observability.analytics.extraction import ExtractedEvent, shipped_extractors
from winter_fleet.hub.domain.observability.analytics.extraction import extract_events as _extract_events
from winter_fleet.hub.domain.observability.transcripts import TranscriptTurn, TurnSidechain, TurnToolCall


def extract_events(turns: list[TranscriptTurn], *, normalizer_version: str) -> list[ExtractedEvent]:
    return _extract_events(turns, normalizer_version=normalizer_version, extractors=shipped_extractors())


_DIALECT = "claude-code-jsonl/2"


def _tool_turn(
    index: int,
    name: str,
    input: dict[str, object],
    *,
    timestamp: str | None = None,
    sidechain: TurnSidechain | None = None,
) -> TranscriptTurn:
    return TranscriptTurn(
        index=index,
        kind="tool",
        timestamp=timestamp,
        text="",
        tool=TurnToolCall(
            name=name,
            input=input,
            input_unparsed=None,
            input_shape="object",
            tool_use_id=f"t{index}",
            output=None,
            output_truncated=False,
        ),
        thinking_redacted=False,
        sidechain=sidechain,
        truncated=False,
    )


def _env_turn(index: int) -> TranscriptTurn:
    return TranscriptTurn(
        index=index,
        kind="env",
        timestamp=None,
        text="hello",
        tool=None,
        thinking_redacted=False,
        sidechain=None,
        truncated=False,
    )


# --- main-lane recognition ---------------------------------------------------


def test_a_read_call_with_a_concrete_path_mints_a_file_read_event() -> None:
    turns = [_tool_turn(0, "Read", {"file_path": "src/a.py"}, timestamp="2026-08-12T10:00:00Z")]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert len(events) == 1
    event = events[0]
    assert event.kind == KIND_FILE_READ
    assert event.turn_path == "0"
    assert event.occurrence == 0
    assert event.payload == {"tool_name": "Read", "path": "src/a.py"}
    assert event.subject == "src/a.py"
    assert event.tool == "Read"
    assert event.depth == 0
    assert event.agent_type is None
    assert event.occurred_at is not None and event.occurred_at.isoformat() == "2026-08-12T10:00:00+00:00"


def test_a_grep_call_mints_no_file_read_event() -> None:
    """A pattern search is a different act — never a file_read."""
    turns = [_tool_turn(0, "Grep", {"pattern": "TODO"})]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert events == []


def test_a_skill_call_mints_a_skill_invocation_event() -> None:
    turns = [_tool_turn(0, "Skill", {"skill": "wf-commit"})]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert len(events) == 1
    assert events[0].kind == KIND_SKILL_INVOCATION
    assert events[0].payload == {"skill_name": "wf-commit"}
    assert events[0].subject == "wf-commit"
    assert events[0].tool == "Skill"


def test_an_agent_call_mints_an_agent_spawn_event() -> None:
    """The Claude Code harness names the subagent-spawn tool ``Agent``."""
    turns = [_tool_turn(0, "Agent", {"subagent_type": "explorer", "prompt": "find X"})]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert len(events) == 1
    assert events[0].kind == KIND_AGENT_SPAWN
    assert events[0].payload == {"agent_type": "explorer"}
    assert events[0].subject == "explorer"
    assert events[0].tool == "Agent"


def test_an_agent_call_with_no_subagent_type_mints_no_event() -> None:
    turns = [_tool_turn(0, "Agent", {"prompt": "find X"})]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert events == []


@pytest.mark.parametrize("tool_name", ["TaskUpdate", "TaskCreate"])
def test_a_non_spawn_tool_call_mints_no_agent_spawn_event(tool_name: str) -> None:
    """Neighboring tool names never match the spawn gate."""
    turns = [_tool_turn(0, tool_name, {"subagent_type": "explorer"})]

    events = extract_events(turns, normalizer_version=_DIALECT)

    assert events == []


def test_an_env_turn_mints_nothing() -> None:
    events = extract_events([_env_turn(0)], normalizer_version=_DIALECT)

    assert events == []


# --- sidechain depth / nearest-enclosing agent type ---------------------


def test_a_linked_sidechain_turn_carries_depth_one_and_its_own_agent_type() -> None:
    inner = _tool_turn(0, "Read", {"file_path": "inner.py"})
    spawn = _tool_turn(
        0,
        "Agent",
        {"subagent_type": "explorer", "prompt": "find X"},
        sidechain=TurnSidechain(agent_id="a1", agent_type="explorer", link="uuid-chain", turns=[inner]),
    )

    events = extract_events([spawn], normalizer_version=_DIALECT)

    kinds = {e.kind: e for e in events}
    assert kinds[KIND_AGENT_SPAWN].depth == 0
    assert kinds[KIND_AGENT_SPAWN].agent_type is None
    assert kinds[KIND_FILE_READ].depth == 1
    assert kinds[KIND_FILE_READ].agent_type == "explorer"
    assert kinds[KIND_FILE_READ].turn_path == "0.0"


def test_an_agent_call_nested_in_a_sidechain_mints_an_agent_spawn_event_at_depth_one() -> None:
    """A spawn recognized from inside a sidechain, not just the main lane."""
    nested_spawn = _tool_turn(0, "Agent", {"subagent_type": "coder", "prompt": "implement"})
    outer_spawn = _tool_turn(
        0,
        "Agent",
        {"subagent_type": "explorer", "prompt": "find X"},
        sidechain=TurnSidechain(agent_id="a1", agent_type="explorer", link="uuid-chain", turns=[nested_spawn]),
    )

    events = extract_events([outer_spawn], normalizer_version=_DIALECT)

    spawns = [e for e in events if e.kind == KIND_AGENT_SPAWN]
    assert len(spawns) == 2
    nested = next(e for e in spawns if e.turn_path == "0.0")
    assert nested.depth == 1
    assert nested.agent_type == "explorer"
    assert nested.subject == "coder"


def test_a_nested_sidechain_turn_carries_depth_two_and_the_nearest_enclosing_agent_type() -> None:
    """A depth-2 read: the inner sidechain's own agent type wins, not the outer one's."""
    innermost = _tool_turn(0, "Read", {"file_path": "deep.py"})
    middle_spawn = _tool_turn(
        0,
        "Agent",
        {"subagent_type": "coder", "prompt": "implement"},
        sidechain=TurnSidechain(agent_id="a2", agent_type="coder", turns=[innermost], link="uuid-chain"),
    )
    outer_spawn = _tool_turn(
        0,
        "Agent",
        {"subagent_type": "reviewer", "prompt": "review"},
        sidechain=TurnSidechain(agent_id="a1", agent_type="reviewer", turns=[middle_spawn], link="uuid-chain"),
    )

    events = extract_events([outer_spawn], normalizer_version=_DIALECT)

    reads = [e for e in events if e.kind == KIND_FILE_READ]
    assert len(reads) == 1
    assert reads[0].depth == 2
    assert reads[0].agent_type == "coder"
    assert reads[0].turn_path == "0.0.0"


def test_an_unresolved_sidechain_turn_carries_depth_but_no_agent_type() -> None:
    """An unresolved link's own agent type is honestly ``None`` — never borrowed
    from an ancestor sidechain."""
    inner = _tool_turn(0, "Read", {"file_path": "orphan.py"})
    spawn = _tool_turn(
        0,
        "Agent",
        {"subagent_type": "explorer", "prompt": "find X"},
        sidechain=TurnSidechain(agent_id=None, agent_type=None, link="unlinked", turns=[inner]),
    )

    events = extract_events([spawn], normalizer_version=_DIALECT)

    reads = [e for e in events if e.kind == KIND_FILE_READ]
    assert len(reads) == 1
    assert reads[0].depth == 1
    assert reads[0].agent_type is None


# --- dialect vocabulary --------------------------------------------------


def test_an_unknown_dialect_derives_zero_events() -> None:
    turns = [
        _tool_turn(0, "Read", {"file_path": "a.py"}),
        _tool_turn(1, "Skill", {"skill": "wf-commit"}),
        _tool_turn(2, "Agent", {"subagent_type": "explorer"}),
    ]

    events = extract_events(turns, normalizer_version="some-other-harness/1")

    assert events == []


def test_a_future_opencode_version_derives_zero_events() -> None:
    turns = [_tool_turn(0, "task", {"subagent_type": "explorer"})]

    events = extract_events(turns, normalizer_version="opencode-export/2")

    assert events == []


def test_a_malformed_normalizer_version_derives_zero_events() -> None:
    turns = [_tool_turn(0, "task", {"subagent_type": "explorer"})]

    events = extract_events(turns, normalizer_version="not-a-real-dialect")

    assert events == []


# --- OpenCode dialect -------------------------------------------

_OPENCODE = "opencode-export/1"


def test_opencode_task_call_mints_an_agent_spawn_event() -> None:
    """OpenCode's own child-agent-spawn tool is ``task``, its argument key
    ``subagent_type`` (proven against the live ``src/winter_fleet/runner/harness/contracts/opencode/1.18.33/`` capture)."""
    turns = [_tool_turn(0, "task", {"subagent_type": "explorer", "prompt": "find X"})]

    events = extract_events(turns, normalizer_version=_OPENCODE)

    assert len(events) == 1
    assert events[0].kind == KIND_AGENT_SPAWN
    assert events[0].payload == {"agent_type": "explorer"}
    assert events[0].subject == "explorer"
    assert events[0].tool == "task"


def test_opencode_task_call_with_no_subagent_type_mints_no_event() -> None:
    turns = [_tool_turn(0, "task", {"prompt": "find X"})]

    events = extract_events(turns, normalizer_version=_OPENCODE)

    assert events == []


def test_opencode_read_call_mints_a_file_read_event() -> None:
    """OpenCode's read tool is ``read``, its path key ``filePath`` (proven against the live
    ``src/winter_fleet/runner/harness/contracts/opencode/1.18.33/`` capture)."""
    turns = [_tool_turn(0, "read", {"filePath": "/w/a.py", "offset": 1})]

    events = extract_events(turns, normalizer_version=_OPENCODE)

    assert len(events) == 1
    assert events[0].kind == KIND_FILE_READ
    assert events[0].subject == "/w/a.py"
    assert events[0].tool == "read"


def test_opencode_skill_call_mints_a_skill_invocation_event() -> None:
    """OpenCode's skill tool is ``skill``, its name key ``name`` (proven against the live
    ``src/winter_fleet/runner/harness/contracts/opencode/1.18.33/`` capture)."""
    turns = [_tool_turn(0, "skill", {"name": "wf-commit"})]

    events = extract_events(turns, normalizer_version=_OPENCODE)

    assert len(events) == 1
    assert events[0].kind == KIND_SKILL_INVOCATION
    assert events[0].subject == "wf-commit"
    assert events[0].tool == "skill"


def test_opencode_does_not_recognize_claude_code_tool_names() -> None:
    turns = [
        _tool_turn(0, "Read", {"file_path": "a.py"}),
        _tool_turn(1, "Skill", {"skill": "wf-commit"}),
    ]

    assert extract_events(turns, normalizer_version=_OPENCODE) == []


def test_opencode_linked_child_spawn_carries_nested_depth_and_agent_type() -> None:
    nested_spawn = _tool_turn(0, "task", {"subagent_type": "coder", "prompt": "implement"})
    outer_spawn = _tool_turn(
        0,
        "task",
        {"subagent_type": "explorer", "prompt": "find X"},
        sidechain=TurnSidechain(agent_id="a1", agent_type="explorer", link="uuid-chain", turns=[nested_spawn]),
    )

    events = extract_events([outer_spawn], normalizer_version=_OPENCODE)

    spawns = [e for e in events if e.kind == KIND_AGENT_SPAWN]
    assert len(spawns) == 2
    outer = next(e for e in spawns if e.turn_path == "0")
    nested = next(e for e in spawns if e.turn_path == "0.0")
    assert outer.depth == 0
    assert outer.agent_type is None
    assert nested.depth == 1
    assert nested.agent_type == "explorer"
    assert nested.subject == "coder"


def test_opencode_unlinked_child_stays_analyzable_with_no_fabricated_spawn() -> None:
    """An unlinked OpenCode sidechain keeps its own agent type — the child's own,
    never an ancestor's — and produces no fabricated parent spawn event."""
    inner = _tool_turn(0, "task", {"subagent_type": "coder", "prompt": "implement"})
    outer = _tool_turn(
        0,
        "bash",
        {"command": "echo hi"},
        sidechain=TurnSidechain(agent_id=None, agent_type="explorer", link="unlinked", turns=[inner]),
    )

    events = extract_events([outer], normalizer_version=_OPENCODE)

    spawns = [e for e in events if e.kind == KIND_AGENT_SPAWN]
    assert len(spawns) == 1
    assert spawns[0].turn_path == "0.0"
    assert spawns[0].depth == 1
    assert spawns[0].agent_type == "explorer"
    assert spawns[0].subject == "coder"


def test_claude_code_recognition_is_unchanged_by_the_registry_move() -> None:
    """Regression: the registry-backed dispatch preserves Claude Code's own behavior."""
    turns = [
        _tool_turn(0, "Read", {"file_path": "a.py"}),
        _tool_turn(1, "Skill", {"skill": "wf-commit"}),
        _tool_turn(2, "Agent", {"subagent_type": "explorer"}),
    ]

    events = extract_events(turns, normalizer_version=_DIALECT)

    kinds = {e.kind for e in events}
    assert kinds == {KIND_FILE_READ, KIND_SKILL_INVOCATION, KIND_AGENT_SPAWN}


# --- OpenCode 2 dialect -----------------------------------------

_OPENCODE_V2 = "opencode-v2/1"


@pytest.mark.parametrize(
    ("tool", "arguments", "kind", "subject"),
    [
        ("read", {"path": "NOTES.md"}, KIND_FILE_READ, "NOTES.md"),
        ("skill", {"id": "proof-skill"}, KIND_SKILL_INVOCATION, "proof-skill"),
        ("subagent", {"agent": "general", "prompt": "go"}, KIND_AGENT_SPAWN, "general"),
    ],
)
def test_opencode_2_calls_mint_their_events(tool: str, arguments: dict[str, object], kind: str, subject: str) -> None:
    """OpenCode 2's tools and argument keys, proven against the live 2.1.4 capture."""
    events = extract_events([_tool_turn(0, tool, arguments)], normalizer_version=_OPENCODE_V2)

    assert [(event.kind, event.subject, event.tool) for event in events] == [(kind, subject, tool)]


def test_opencode_2_does_not_recognize_opencode_1_argument_keys() -> None:
    turns = [_tool_turn(0, "read", {"filePath": "a.py"}), _tool_turn(1, "task", {"subagent_type": "coder"})]

    assert extract_events(turns, normalizer_version=_OPENCODE_V2) == []
