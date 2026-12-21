"""Claude Code's config section — ``[claude_code]``, ``[models.aliases]``/``[effort.aliases]``,
and the legacy top-level keys it predates its table with (``harness_binary``,
``harness_permission_mode``, ``worker_settings_path``, ``claude_code_credentials_path``).

Imports nothing from :mod:`winter_fleet.runner.config`: the config module reads this section."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.config_keys import (
    BOOLEAN,
    INTEGER,
    OPEN_TABLE,
    STRING,
    STRING_LIST,
    TABLE,
    ConfigKey,
    ConfigView,
    Lifetime,
)
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.setting_names import RUNNER_HARNESS_BINARY
from winter_fleet.runner.config_table import ConfigError, Table
from winter_fleet.runner.harness.claude_code.transcript_limits import DEFAULT_TRANSCRIPT_LIMITS, TranscriptLimits
from winter_fleet.runner.harness.declaration import RunnerPathKey, RuntimeFile

# The immutable owner code every existing production session binds.
CLAUDE_CODE_HARNESS_ID = "claude_code"
DEFAULT_HARNESS_BINARY = "claude"
# The variable that relocates Claude Code's config and session home.
CLAUDE_CONFIG_DIR_VARIABLE = "CLAUDE_CONFIG_DIR"
# Injected per feature env, so a fresh `runner init` names the env's harness binary.
ENV_HARNESS_BINARY = RUNNER_HARNESS_BINARY.name
# The runner-owned worker hook file `init` scaffolds, delivering the heartbeat hook.
WORKER_SETTINGS_FILENAME = "worker-settings.json"


@domain_model
@dataclass(frozen=True)
class ClaudeCodeSection:
    """Claude Code's parsed section."""

    #: `harness_binary` or `[claude_code].binary` — mock-claude-code in tests, `claude` in prod.
    binary: str = DEFAULT_HARNESS_BINARY
    #: `[claude_code].enabled` — false excludes Claude Code from new work and advertisement.
    enabled: bool = True
    #: Legacy `--permission-mode` override: `None` lets autonomy map, empty passes no flag.
    permission_mode: str | None = None
    #: The runner-owned worker hook file.
    worker_settings_path: str | None = None
    #: Override for the health probe's own credential file; `None` is its own default.
    credentials_path: str | None = None
    #: Tier aliases onto Claude Code's model names; one neither this nor the adapter maps is skipped.
    model_aliases: tuple[tuple[str, str], ...] = ()
    #: `[models].supported` — the native names or glob patterns this binding accepts; `None` takes the adapter's
    #: built-in vocabulary, an explicit empty tuple means no native names.
    supported_models: tuple[str, ...] | None = None
    #: Effort alias mappings onto the `low|medium|high|max` ordinal; the well-known four need no entry.
    effort_aliases: tuple[tuple[str, str], ...] = ()
    #: `[claude_code].default_model` — the model a worker runs on when nothing expressed a preference, pinned so a
    #: spawn never inherits the operator's ambient default.
    default_model: str = "claude-opus-5"
    #: `[claude_code.transcript]` — the byte bounds a transcript read stays within.
    transcript_limits: TranscriptLimits = DEFAULT_TRANSCRIPT_LIMITS

    @property
    def harness_id(self) -> str:
        return CLAUDE_CODE_HARNESS_ID

    @property
    def configured_tiers(self) -> tuple[tuple[str, str], ...]:
        return self.model_aliases

    def autonomy_override(self) -> str | None:
        return "legacy harness_permission_mode" if self.permission_mode is not None else None

    def settings_values(self) -> dict[str, object]:
        return {
            "claude_code.enabled": self.enabled,
            "claude_code.binary": self.binary,
            "claude_code.default_model": self.default_model,
            "claude_code.transcript.max_file_bytes": self.transcript_limits.max_file_bytes,
            "claude_code.transcript.max_batch_bytes": self.transcript_limits.max_batch_bytes,
            "claude_code.transcript.context_tail_bytes": self.transcript_limits.context_tail_bytes,
            "models.supported": self.supported_models,
            "models.aliases": dict(self.model_aliases),
            "effort.aliases": dict(self.effort_aliases),
        }

    def root_toml(self) -> str:
        settings = f'"{self.worker_settings_path}"' if self.worker_settings_path else '""'
        return f"worker_settings_path = {settings}\n" + (
            f'claude_code_credentials_path = "{self.credentials_path}"\n'
            if self.credentials_path is not None
            else '# claude_code_credentials_path = "/path/to/.credentials.json"  # override the worker\'s config home\n'
        )

    def table_toml(self) -> str:
        return (
            "\n# The Claude Code binding: `enabled = false` leaves it unbound and unadvertised.\n"
            + "[claude_code]\n"
            + f"enabled = {'true' if self.enabled else 'false'}\n"
            + f'binary = "{self.binary}"\n'
            + (
                f"default_model = {json.dumps(self.default_model)}\n"
                if self.default_model != ClaudeCodeSection.default_model
                else ""
            )
            + _transcript_toml(self.transcript_limits)
            + "\n# Model and effort tier aliases — how THIS runner's harness resolves the\n"
            + "# harness-agnostic names a graph's `sessions:` declaration (or a chunk default) uses.\n"
            + "# The Claude Code adapter ships built-in defaults for the three standard tiers\n"
            + "# (blizzard:frontier/advanced/basic), so a zero-config runner needs no entry here;\n"
            + "# an entry overrides the built-in. An unmapped alias is skipped at resolution, never\n"
            + "# a spawn failure. Effort maps onto the low|medium|high|max ordinal.\n"
            + "[models]\n"
            + "# The native model names (exact, or `*` globs) this binding supports. Absent, it takes the\n"
            + "# built-in vocabulary; the list replaces it. Alias targets above bypass it.\n"
            + (
                f"supported = {json.dumps(list(self.supported_models))}\n"
                if self.supported_models is not None
                else '# supported = ["fable", "opus", "sonnet", "haiku", "claude-*"]  # the default\n'
            )
            + "\n[models.aliases]\n"
            + "".join(f'"{alias}" = "{native}"\n' for alias, native in self.model_aliases)
            + "\n[effort.aliases]\n"
            + "".join(f'"{alias}" = "{native}"\n' for alias, native in self.effort_aliases)
        )


@domain_model
@dataclass(frozen=True)
class ClaudeCodeSectionKind:
    """Reads, defaults, and scaffolds :class:`ClaudeCodeSection`."""

    @property
    def harness_id(self) -> str:
        return CLAUDE_CODE_HARNESS_ID

    @property
    def table(self) -> str:
        return "claude_code"

    @property
    def runtime_files(self) -> tuple[RuntimeFile, ...]:
        return (RuntimeFile(WORKER_SETTINGS_FILENAME, "the claude-code harness's worker settings"),)

    @property
    def path_keys(self) -> tuple[RunnerPathKey, ...]:
        return (
            RunnerPathKey(("worker_settings_path",), "ClaudeCodeSection.worker_settings_path"),
            RunnerPathKey(("claude_code_credentials_path",), "ClaudeCodeSection.credentials_path"),
        )

    @property
    def keys(self) -> tuple[ConfigKey, ...]:
        return (
            ConfigKey("claude_code", TABLE),
            ConfigKey("claude_code.enabled", BOOLEAN, default=ClaudeCodeSection.enabled, lifetime=Lifetime.PASS),
            ConfigKey("claude_code.binary", STRING, default=DEFAULT_HARNESS_BINARY, lifetime=Lifetime.SESSION),
            ConfigKey(
                "claude_code.default_model", STRING, default=ClaudeCodeSection.default_model, lifetime=Lifetime.SESSION
            ),
            ConfigKey("claude_code.transcript", TABLE),
            *(
                ConfigKey(
                    f"claude_code.transcript.{name}",
                    INTEGER,
                    default=getattr(TranscriptLimits, name),
                    lifetime=Lifetime.SESSION,
                )
                for name in _TRANSCRIPT_LIMIT_NAMES
            ),
            ConfigKey("models", TABLE),
            ConfigKey("models.supported", STRING_LIST, lifetime=Lifetime.SESSION),
            ConfigKey("models.aliases", OPEN_TABLE, lifetime=Lifetime.SESSION),
            ConfigKey("effort", TABLE),
            ConfigKey("effort.aliases", OPEN_TABLE, lifetime=Lifetime.SESSION),
            ConfigKey(
                "harness_binary", STRING, deprecated=True, replaced_by="claude_code.binary", lifetime=Lifetime.SESSION
            ),
            ConfigKey(
                "harness_permission_mode",
                STRING,
                deprecated=True,
                replaced_by="harness.autonomy",
                lifetime=Lifetime.SESSION,
            ),
            ConfigKey("worker_settings_path", STRING, deprecated=True, lifetime=Lifetime.BOOT),
            ConfigKey("claude_code_credentials_path", STRING, deprecated=True, lifetime=Lifetime.BOOT),
        )

    def parse(self, document: ConfigView, *, root: Path, path: Path) -> ClaudeCodeSection:
        table = Table.of(document.table(self.table))
        if "harness_binary" in document and "binary" in table.view:
            raise ConfigError("set Claude Code's binary once: 'harness_binary' or '[claude_code].binary', not both")
        permission_mode = (
            None if "harness_permission_mode" not in document else str(document.get("harness_permission_mode"))
        )
        if permission_mode is not None and "autonomy" in document.table("harness"):
            raise ConfigError(
                f"set the approval posture once in {path}: 'harness_permission_mode' and '[harness] autonomy' "
                "are both set; keep only '[harness] autonomy'"
            )
        return ClaudeCodeSection(
            binary=str(document.get("harness_binary", table.view.get("binary", DEFAULT_HARNESS_BINARY))),
            enabled=table.boolean("enabled", True),
            permission_mode=permission_mode,
            worker_settings_path=_present(document, "worker_settings_path"),
            credentials_path=_present(document, "claude_code_credentials_path"),
            supported_models=_supported(Table.of(document.table("models"))),
            model_aliases=Table.of(document.table("models")).pairs("aliases"),
            effort_aliases=Table.of(document.table("effort")).pairs("aliases"),
            default_model=_default_model(table),
            transcript_limits=_transcript_limits(table.view.table("transcript")),
        )

    def default(self) -> ClaudeCodeSection:
        return ClaudeCodeSection()

    def scaffold(self, root: Path, environ: Mapping[str, str]) -> ClaudeCodeSection:
        # The worker hook file `init` writes alongside the config; the adapter
        # delivers it as `--settings` so a spawned worker heartbeats.
        return ClaudeCodeSection(
            binary=environ.get(ENV_HARNESS_BINARY, DEFAULT_HARNESS_BINARY),
            worker_settings_path=str(root / WORKER_SETTINGS_FILENAME),
        )


#: The `[claude_code.transcript]` keys, each a :class:`TranscriptLimits` field of the same name.
_TRANSCRIPT_LIMIT_NAMES = ("max_file_bytes", "max_batch_bytes", "context_tail_bytes")


def _default_model(table: Table) -> str:
    """`[claude_code].default_model`, refused when it is not a non-empty string."""
    value = table.view.get("default_model", ClaudeCodeSection.default_model)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"claude_code.default_model must be a non-empty string, got {value!r}")
    return value


def _transcript_limits(table: ConfigView) -> TranscriptLimits:
    """`[claude_code.transcript]`, each limit refused by key when it is not a positive whole number."""
    limits: dict[str, int] = {}
    for name in _TRANSCRIPT_LIMIT_NAMES:
        value = table.get(name, getattr(TranscriptLimits, name))
        if type(value) is not int or value < 1:
            raise ConfigError(f"claude_code.transcript.{name} must be a positive integer, got {value!r}")
        limits[name] = value
    return TranscriptLimits(**limits)


def _transcript_toml(limits: TranscriptLimits) -> str:
    """`[claude_code.transcript]` when any limit is not its default, else nothing."""
    if limits == DEFAULT_TRANSCRIPT_LIMITS:
        return ""
    return "\n[claude_code.transcript]\n" + "".join(
        f"{name} = {getattr(limits, name)}\n" for name in _TRANSCRIPT_LIMIT_NAMES
    )


def _supported(models: Table) -> tuple[str, ...] | None:
    """The declared supported list, or ``None`` when the key is absent."""
    return None if models.get("supported") is None else models.names("supported")


def _present(document: ConfigView, key: str) -> str | None:
    """A legacy root path key whose empty value counts as absent."""
    value = document.get(key)
    return str(value) if value else None


CLAUDE_CODE_SECTION = ClaudeCodeSectionKind()

__all__ = [
    "CLAUDE_CODE_SECTION",
    "DEFAULT_HARNESS_BINARY",
    "ENV_HARNESS_BINARY",
    "WORKER_SETTINGS_FILENAME",
    "ClaudeCodeSection",
    "ClaudeCodeSectionKind",
]
