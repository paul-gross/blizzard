"""Analytics dialect registry — the recognition registry keyed
by a segment's own exact ``normalizer_version``. A kind absent from a dialect
derives zero events of that kind; a version absent from :data:`DIALECTS`
derives zero events at all (``bzh:domain-core``). Version keys stay string
literals (``tests/guards/test_layering.py::test_hub_does_not_import_runner``)."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.observability.analytics.events import (
    KIND_AGENT_SPAWN,
    KIND_FILE_READ,
    KIND_SKILL_INVOCATION,
)


@domain_model
@dataclass(frozen=True)
class DialectEntry:
    """One kind's recognition parameters for one dialect: the tool name that
    kind's calls arrive as, and the argument key carrying its subject."""

    tool_name: str
    argument_key: str


#: Claude Code's normalizer stamp and per-kind recognition parameters.
_CLAUDE_CODE_JSONL_2: dict[str, DialectEntry] = {
    KIND_FILE_READ: DialectEntry(tool_name="Read", argument_key="file_path"),
    KIND_SKILL_INVOCATION: DialectEntry(tool_name="Skill", argument_key="skill"),
    KIND_AGENT_SPAWN: DialectEntry(tool_name="Agent", argument_key="subagent_type"),
}

#: OpenCode's recognition parameters — each proven against the live captures under
#: ``src/winter_fleet/runner/harness/contracts/opencode/``, never authored
#: (``tests/guards/test_analytics_dialect_corpus_guard.py``).
_OPENCODE_EXPORT_1: dict[str, DialectEntry] = {
    KIND_FILE_READ: DialectEntry(tool_name="read", argument_key="filePath"),
    KIND_SKILL_INVOCATION: DialectEntry(tool_name="skill", argument_key="name"),
    KIND_AGENT_SPAWN: DialectEntry(tool_name="task", argument_key="subagent_type"),
}

#: OpenCode 2's, proven against the live 2.x captures under the same directory.
_OPENCODE_V2_1: dict[str, DialectEntry] = {
    KIND_FILE_READ: DialectEntry(tool_name="read", argument_key="path"),
    KIND_SKILL_INVOCATION: DialectEntry(tool_name="skill", argument_key="id"),
    KIND_AGENT_SPAWN: DialectEntry(tool_name="subagent", argument_key="agent"),
}

#: Every registered dialect, keyed by the segment's own exact normalizer_version.
DIALECTS: dict[str, dict[str, DialectEntry]] = {
    "claude-code-jsonl/2": _CLAUDE_CODE_JSONL_2,
    "opencode-export/1": _OPENCODE_EXPORT_1,
    "opencode-v2/1": _OPENCODE_V2_1,
}
