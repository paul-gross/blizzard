"""Harness-neutral logic shared by every coding-harness binding (``bzh:pluggable-seams``).

Not a base class either adapter must inherit — only what was implemented nearly verbatim
in both ``src/winter_fleet/runner/harness/claude_code/adapter.py`` and
``src/winter_fleet/runner/harness/opencode/adapter.py`` lives here: the identity env, the
``<Choice>`` scan, and the model-resolution skeleton."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation import worker_identity as identity_names
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.trace_export.settings import SUPPORTED_PROTOCOL
from winter_fleet.runner.harness.adapter import HarnessSpawnError, WorkerPreamble
from winter_fleet.runner.harness.internal.env_file_text import EnvFileText
from winter_fleet.runner.harness.json_value import JsonObject, decode_json
from winter_fleet.runner.harness.session_settings import SessionEnvironment
from winter_fleet.runner.harness.telemetry_signals import TelemetrySignal
from winter_fleet.runner.process.child_env import AllowlistedEnv, IEnvFileText, WorkerEnvFileError

_log = get_logger("winter_fleet.runner.harness")

#: Every per-spawn identity name :func:`build_identity_env` writes, in both spellings.
IDENTITY_VARIABLES = identity_names.IDENTITY_VARIABLES
#: OpenTelemetry's trace carrier, written beside both spellings of the identity trace parent.
TRACEPARENT_VARIABLE = "TRACEPARENT"
#: The prefix of winter's own exporter names, which the runner alone hands a worker.
WINTER_OTEL_PREFIX = "WINTER_OTEL_"

# The literal `<Choice>{name}</Choice>` reply delimiters, declared once for both adapters.
CHOICE_OPEN = "<Choice>"
CHOICE_CLOSE = "</Choice>"

# The named `version` semver capture group both bindings' `--version` patterns embed.
SEMVER_VERSION_GROUP = (
    r"(?P<version>\d+\.\d+\.\d+"
    r"(?:(?:-[0-9A-Za-z][0-9A-Za-z.-]*)|(?:\+[0-9A-Za-z][0-9A-Za-z.-]*)|(?:\.[0-9A-Za-z][0-9A-Za-z.-]*))?)"
)

#: Cap each text / thinking / tool-output transcript block at this many characters.
MAX_BLOCK_CHARS = 1024 * 1024

_COMPACTION_WINDOW = re.compile(r"auto|(?P<count>[0-9]+)(?P<thousands>[kK]?)")


def cap_block(raw: str) -> tuple[str, bool]:
    """``raw`` capped at :data:`MAX_BLOCK_CHARS` characters, and whether it was cut. The cap is
    read at call time, so a test that patches it takes effect."""
    if len(raw) > MAX_BLOCK_CHARS:
        return raw[:MAX_BLOCK_CHARS], True
    return raw, False


@domain_model
@dataclass(frozen=True)
class CompactionWindow:
    """A well-formed compaction-window spelling: ``auto`` (``tokens`` is ``None``) or a token count."""

    spelling: str
    tokens: int | None


@domain_model
@dataclass(frozen=True)
class InvalidCompactionWindow:
    """A compaction-window spelling outside ``auto|[0-9]+[kK]?``."""

    spelling: str


def parse_compaction_window(value: str | None) -> CompactionWindow | InvalidCompactionWindow | None:
    """``None`` for no window, else the parsed window or the invalid spelling. Case-sensitive, ASCII
    digits only, no whitespace tolerance; a ``k``/``K`` suffix multiplies by 1000."""
    if value is None:
        return None
    match = _COMPACTION_WINDOW.fullmatch(value)
    if match is None:
        return InvalidCompactionWindow(value)
    if match["count"] is None:
        return CompactionWindow(value, None)
    return CompactionWindow(value, int(match["count"]) * (1000 if match["thousands"] else 1))


def decode_json_object(text: str) -> JsonObject:
    """``text`` decoded as a JSON object; a document that is valid JSON but not an object fails as invalid JSON does."""
    document = decode_json(text)
    if not isinstance(document, dict):
        raise json.JSONDecodeError("Expecting a JSON object", text, 0)
    return document


def receiver_env(signal: TelemetrySignal, local_api_url: str, lease_token: str) -> dict[str, str]:
    """The one owner of the signal-specific endpoint, protocol and header variables that point a worker's
    exporter at the runner's own receiver for ``signal`` — shared by worker-program traces and by harness
    telemetry capture."""
    return {
        signal.endpoint_variable: f"{local_api_url}/v1/{signal.value}",
        signal.protocol_variable: SUPPORTED_PROTOCOL,
        signal.headers_variable: f"{identity_names.LEASE_TOKEN_HEADER.current}={lease_token}",
    }


def env_file_text() -> IEnvFileText:
    """The reader a worker launch takes its ``[worker] env_file`` through."""
    return EnvFileText()


def captured_environment(env: AllowlistedEnv) -> SessionEnvironment:
    """The environment a launch takes from ``env``, captured once; an unreadable or refused ``[worker] env_file``
    fails the launch as a :class:`HarnessSpawnError` naming the file."""
    try:
        return SessionEnvironment.capture(env, env_file_text())
    except WorkerEnvFileError as exc:
        raise HarnessSpawnError(str(exc)) from exc


def build_identity_env(
    preamble: WorkerPreamble,
    chunk_id: str,
    session_id: str,
    worker_env: AllowlistedEnv | SessionEnvironment,
    *,
    elicitation: bool = False,
) -> dict[str, str]:
    """The per-lease worker-identity child env every binding's ``spawn``/``resume_with_message``/
    ``judge`` is built from: the allowlist plus the identity vars, in both
    spellings, a worker reads to reach the runner. A resumed invocation inherits none of the original
    spawn env, so this rebuilds it exactly like a fresh one; a harness with its own extra
    identity vars layers them on top, never instead."""
    env = worker_env.variables
    identity = {
        identity_names.ENV_IDS: ",".join(e.environment_id for e in preamble.environments),
        identity_names.ENV_WORKDIRS: ",".join(e.workdir for e in preamble.environments),
        identity_names.SESSION_ID: session_id,
        identity_names.CHUNK_ID: chunk_id,
        identity_names.LEASE_ID: preamble.lease_id,
        identity_names.WORKER_URL: preamble.local_api_url,
        identity_names.LEASE_TOKEN: preamble.lease_token,
    }
    ask = identity_names.ASK_CMD
    identity[ask] = env.get(ask.current) or env.get(ask.deprecated) or "winter runner ask"
    if preamble.tmpdir:
        identity[identity_names.TMPDIR] = preamble.tmpdir
    if preamble.traceparent:
        # The CLI reads only the identity spellings; `TRACEPARENT` is OpenTelemetry's carrier name, the same parent.
        identity[identity_names.TRACEPARENT] = preamble.traceparent
        env[TRACEPARENT_VARIABLE] = preamble.traceparent
        if preamble.worker_programs and preamble.lease_token:
            env.update(receiver_env(TelemetrySignal.TRACES, preamble.local_api_url, preamble.lease_token))
            # Winter ignores the generic names and switches on only its own; it appends `/v1/traces` itself.
            env[f"{WINTER_OTEL_PREFIX}EXPORTER_OTLP_ENDPOINT"] = preamble.local_api_url
            env[f"{WINTER_OTEL_PREFIX}EXPORTER_OTLP_HEADERS"] = (
                f"{identity_names.LEASE_TOKEN_HEADER.current.lower()}={preamble.lease_token}"
            )
    if elicitation:
        identity[identity_names.ELICITATION] = "1"
    for name, value in identity.items():
        env.update(identity_names.both_spellings(name, value))
    return env


def resolve_model_strict(resolve_one: Callable[[str], str | None], preferences: Sequence[str]) -> str | None:
    """Left-to-right; first entry ``resolve_one`` resolves wins; unresolvable entries are
    skipped, logged together once a later one resolves; ``None`` when nothing in
    ``preferences`` resolved — no adapter-default fallback (:func:`resolve_model`'s own
    addition). ``resolve_one`` is each harness's own one-entry resolution — the only part
    genuinely shaped by that harness's own native-name vocabulary."""
    skipped: list[str] = []
    for entry in preferences:
        resolved = resolve_one(entry)
        if resolved is not None:
            if skipped:
                _log.info("skipped unresolvable model preferences", skipped=skipped, resolved=resolved)
            return resolved
        skipped.append(entry)
    return None


def resolve_model(
    resolve_one: Callable[[str], str | None],
    default: str,
    preferences: Sequence[str],
    *,
    fallback_label: str | None = None,
) -> str:
    """:func:`resolve_model_strict` plus its one fallback-composing caller: an empty or
    fully-unresolvable ``preferences`` falls back to ``default``, never a spawn failure.
    ``fallback_label`` names what gets logged in ``default``'s place; the *returned* value
    is always ``default`` itself, unaffected by it."""
    resolved = resolve_model_strict(resolve_one, preferences)
    if resolved is not None:
        return resolved
    if preferences:
        _log.info(
            "no model preference resolved; falling back to the adapter default",
            skipped=list(preferences),
            fallback=fallback_label if fallback_label is not None else default,
        )
    return default


def resolvable_tier_ids(builtin_tiers: Mapping[str, str], model_aliases: Mapping[str, str]) -> tuple[str, ...]:
    """Every tier id an adapter can resolve: ``builtin_tiers`` merged with
    the runner's own alias table, an overridden id appearing once — the same
    override-by-key precedence each adapter's own ``_resolve_one_model`` applies.
    Identical for both bindings; only OpenCode's empty ``builtin_tiers`` differs from
    Claude Code's three."""
    return tuple({**builtin_tiers, **model_aliases}.keys())


def find_choice_verdict(text: str) -> str | None:
    """Parse the ``<Choice>{name}</Choice>`` reply into a choice name, else ``None`` — the
    verdict-extraction scan both adapters' own ``parse_verdict`` runs over their own
    harness-specific text (Claude Code's result envelope, OpenCode's concatenated root
    assistant text)."""
    start = text.find(CHOICE_OPEN)
    if start == -1:
        return None
    end = text.find(CHOICE_CLOSE, start)
    if end == -1:
        return None
    name = text[start + len(CHOICE_OPEN) : end].strip()
    return name or None


def text_after_choice_close(text: str) -> str | None:
    """The text following the first ``</Choice>``, else ``None`` when the reply carried
    none at all — the free-text-assessment scan both adapters' own ``parse_assessment``
    runs; each adapter composes its own no-choice-made fallback around the ``None``."""
    close = text.find(CHOICE_CLOSE)
    if close == -1:
        return None
    return text[close + len(CHOICE_CLOSE) :].strip()
