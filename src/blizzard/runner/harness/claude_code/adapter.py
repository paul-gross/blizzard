"""The Claude Code adapter binding (``bzh:pluggable-seams``).

Implements :class:`~blizzard.runner.harness.adapter.IHarnessAdapter` against the ``claude``
non-interactive CLI. ``--permission-mode`` and ``--settings`` are per-invocation, not
session-sticky, so each is reasserted on every resume. Every child env comes from
:class:`AllowlistedEnv`."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from blizzard.foundation.logging import get_logger
from blizzard.foundation.model_support import model_supported
from blizzard.foundation.node_steps import TIER_PREFIX
from blizzard.foundation.roles import domain_model
from blizzard.foundation.usage_kind import UsageKind
from blizzard.runner.harness import harness_shared
from blizzard.runner.harness.adapter import (
    HarnessSpawnError,
    IHarnessAdapter,
    PendingWorkerHandle,
    ResumeHandle,
    WorkerHandle,
    WorkerPreamble,
)
from blizzard.runner.harness.autonomy import Autonomy
from blizzard.runner.harness.binding_selection import IVersionProbe
from blizzard.runner.harness.claude_code import telemetry
from blizzard.runner.harness.claude_code.bundle import ClaudeCodeBundleDelivery
from blizzard.runner.harness.claude_code.execution_stream import observe_stream, read_stream_snapshot
from blizzard.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID, CLAUDE_CONFIG_DIR_VARIABLE
from blizzard.runner.harness.claude_code.settings_compose import PERMISSION_MODES
from blizzard.runner.harness.harness_telemetry_plan import HarnessTelemetryPlan
from blizzard.runner.harness.internal.stdout_target import stdout_target
from blizzard.runner.harness.json_value import JsonObject, JsonValue, decode_json
from blizzard.runner.harness.observation import ExecutionObservation, ExecutionObservationRequest
from blizzard.runner.harness.overload import ProviderOverload
from blizzard.runner.harness.process_launch import IProcessLauncher
from blizzard.runner.harness.session_settings import SessionEnvironment, SessionSettings
from blizzard.runner.harness.spawn_cwd import SpawnCwd
from blizzard.runner.harness.transcript import IHarnessTranscriptSource, NullTranscriptSource
from blizzard.runner.harness.usage import UsageLimit, UsageSample
from blizzard.runner.node_steps.envelope import Envelope
from blizzard.runner.process.child_env import AllowlistedEnv
from blizzard.runner.process.child_processes import Stream
from blizzard.runner.process.probe import IProcessProbe

_log = get_logger("blizzard.runner.harness")

# The model a worker runs on when nothing expressed a preference, pinned so a spawn never
# inherits the operator's ambient default.
DEFAULT_WORKER_MODEL = "claude-opus-5"

# Built-in tier mappings, so a zero-config runner resolves the standard tiers; overridden
# entry-by-entry by the runner's own table. Unordered roles, not a scale.
_BUILTIN_TIERS = {
    "blizzard:frontier": "fable",
    "blizzard:advanced": "opus",
    "blizzard:basic": "sonnet",
}

# The native names recognized without a tier alias when the runner declares no `[models] supported` list —
# which is what lets an unrecognized one be **skipped** as another harness's rather than handed to a CLI that
# rejects it. Exact names or glob patterns, matched by ``foundation.model_support``.
DEFAULT_SUPPORTED_MODELS: tuple[str, ...] = ("fable", "opus", "sonnet", "haiku", "claude-*")

# The well-known effort ordinal, extended by the runner's ``[effort.aliases]`` — which is
# also how a deployment reaches a native tier outside the ordinal.
_EFFORT_ORDINAL = frozenset({"low", "medium", "high", "max"})

# The synthetic record's own reset-time phrasing (the 2026-09-05 shape):
# "resets 5:40pm (America/Chicago)" — a clock time in an IANA zone, never a duration.
_RATE_LIMIT_RESET_RE = re.compile(r"resets\s+(\d{1,2}):(\d{2})\s*([ap]m)\s*\(([^)]+)\)", re.IGNORECASE)

# An overloaded synthetic record's own text names the status or the provider's own error
# name — never a generic 5xx: any other server error stays unclassified.
_OVERLOAD_TEXT_RE = re.compile(r"529|overloaded", re.IGNORECASE)

# A worker invocation's stdout format: one event per line, ending in the `result` envelope. `stream-json` needs
# `--verbose` in print mode. A judgement keeps the single `json` envelope.
_WORKER_OUTPUT_FORMAT = ("--output-format", "stream-json", "--verbose")


def _as_int(value: JsonValue) -> int:
    """``value`` as a count, or ``0`` — a numeric usage field reads as ``int()`` reads it, a malformed one as absent."""
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else 0
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _matches_model(expected: str, observed: str) -> bool:
    return observed == expected or observed.startswith(f"{expected}-") or observed.startswith(f"claude-{expected}-")


@domain_model
@dataclass(frozen=True)
class ResultEnvelope:
    """A worker invocation's final ``result`` envelope — the one line of a judgement's ``json``
    output, or the last event of a worker's ``stream-json`` output.

    A killed worker's stdout can carry partial or non-JSON lines ahead of (or instead of) the
    final envelope, so :meth:`of` scans in reverse and skips anything that fails to parse."""

    fields: Mapping[str, JsonValue]

    @classmethod
    def of(cls, output: str) -> ResultEnvelope | None:
        for raw_line in reversed(output.splitlines()):
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                decoded = decode_json(line)
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, dict) and ("result" in decoded or decoded.get("type") == "result"):
                return cls(decoded)
        return None

    @property
    def result(self) -> str:
        # Absent on a SIGINT drain's `error_during_execution` envelope: no assistant
        # reply survived, so there is no result text to report.
        return str(self.fields.get("result", ""))

    @property
    def usage(self) -> Mapping[str, JsonValue] | None:  # ast-grep-ignore: bzh:property-delegates
        usage = self.fields.get("usage")
        return usage if isinstance(usage, dict) else None

    @property
    def model(self) -> str | None:  # ast-grep-ignore: bzh:property-delegates
        model = self.fields.get("model")
        return model if isinstance(model, str) and model else None

    @property
    def cost_usd(self) -> float | None:  # ast-grep-ignore: bzh:property-delegates
        cost = self.fields.get("total_cost_usd")
        return float(cost) if isinstance(cost, int | float) else None

    @property
    def cost_scope_tokens(self) -> int | None:  # ast-grep-ignore: bzh:property-delegates
        """The tokens ``total_cost_usd`` was charged for, summed across every model the
        envelope's ``modelUsage`` breaks out — sub-models the top-level ``usage`` omits
        included, since the cost figure covers them too. ``None`` when the envelope
        carries no breakdown, which says the figure is this invocation's alone."""
        breakdown = self.fields.get("modelUsage")
        if not isinstance(breakdown, dict):
            return None
        fields = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
        total = 0
        for entry in breakdown.values():
            if not isinstance(entry, dict):
                continue
            total += sum(_as_int(entry.get(field)) for field in fields)
        return total


class ClaudeCodeAdapter:
    """The Claude Code binding. Dumb: translates the CLI surface, never decides."""

    def __init__(
        self,
        binary: str = "claude",
        *,
        settings_path: str | None = None,
        bundle: ClaudeCodeBundleDelivery | None = None,
        autonomy: Autonomy = Autonomy.Dangerous,
        permission_mode: str | None = None,
        model: str = DEFAULT_WORKER_MODEL,
        worker_env: AllowlistedEnv,
        model_aliases: Sequence[tuple[str, str]] = (),
        effort_aliases: Sequence[tuple[str, str]] = (),
        supported_models: Sequence[str] | None = None,
        transcript_source: IHarnessTranscriptSource | None = None,
        process: IProcessProbe,
        launcher: IProcessLauncher,
        versions: IVersionProbe,
        harness_telemetry: HarnessTelemetryPlan | None = None,
        transcript_root: str = "",
        bundle_path: str | None = None,
    ) -> None:
        self._binary = binary
        self._transcript_root = transcript_root
        self._bundle_path = bundle_path
        self._versions = versions
        self._harness_telemetry = harness_telemetry or HarnessTelemetryPlan()
        self._settings_path = settings_path
        # The published bundle's composed settings and companion files; it supersedes the
        # runner's own hook file, which the composition already folded in.
        self._bundle = bundle
        self._model = model
        # The runner's own tier tables (``[models.aliases]`` /
        # ``[effort.aliases]``), overriding this adapter's built-ins entry by entry.
        self._model_aliases = dict(model_aliases)
        self._effort_aliases = dict(effort_aliases)
        # The effective native-name list: the declared one replaces the built-in vocabulary outright.
        self._supported_models = DEFAULT_SUPPORTED_MODELS if supported_models is None else tuple(supported_models)
        # Values already logged as unrecognized, so the notice fires once per value.
        self._unrecognized_efforts: set[str] = set()
        self._unrecognized_compaction_windows: set[str] = set()
        # The legacy `harness_permission_mode` override: a non-empty string replaces the
        # mapped flags entirely, an empty one omits them, `None` defers to `autonomy`.
        self._autonomy = autonomy
        self._permission_override = permission_mode
        # The one allowlisted env (``bzh:worker-env-allowlist``) every child this adapter
        # launches is built from — the declared passthrough plus any `PATH` prepend.
        self._worker_env = worker_env
        # Injected, never self-constructed (`bzh:dependency-injection`); the null source
        # serves the construction sites that need no real one.
        self._transcript_source: IHarnessTranscriptSource = transcript_source or NullTranscriptSource()
        # The pid-liveness seam (`bzh:pluggable-seams`); the Linux `/proc` reference binding
        # is the only production substitute, always injected (`bzh:dependency-injection`).
        self._process: IProcessProbe = process
        # Injected, never self-constructed (`bzh:dependency-injection`): ONE launcher, both bindings.
        self._launcher: IProcessLauncher = launcher

    @property
    def worker_env(self) -> AllowlistedEnv:
        return self._worker_env

    def launch_settings(
        self,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        *,
        prompt_prefix: str = "",
    ) -> SessionSettings:
        return SessionSettings(
            model,
            effort,
            compaction_window,
            binary=self._binary,
            default_model=self._model,
            autonomy=self._autonomy,
            environment=SessionEnvironment.capture(self._worker_env),
            settings_path=self._settings_path,
            settings_argv=tuple(self.settings_args()),
            permission_override=self._permission_override,
            telemetry=self._harness_telemetry,
            harness_id=CLAUDE_CODE_HARNESS_ID,
            home_environment_keys=(CLAUDE_CONFIG_DIR_VARIABLE,),
            transcript_root=self._transcript_root,
            bundle_path=self._bundle_path,
            model_aliases=tuple(self._model_aliases.items()),
            effort_aliases=tuple(self._effort_aliases.items()),
            supported_models=self._supported_models,
            prompt_prefix=prompt_prefix,
        )

    @property
    def settings_path(self) -> str | None:
        return self._settings_path

    @property
    def permission_override(self) -> str | None:
        return self._permission_override

    @property
    def autonomy(self) -> Autonomy:
        return self._autonomy

    def observe_version(self) -> str | None:
        """See ``src/blizzard/runner/harness/adapter.py``'s ``IHarnessWorkerLifecycle.observe_version``."""
        return self._versions.observe_version(self._binary)

    def resolve_model(self, preferences: Sequence[str]) -> str:
        """Left-to-right; first entry that resolves wins; an empty or fully-unresolvable list
        falls back to the adapter default. Shared with OpenCode
        (``harness_shared.resolve_model``); ``_resolve_one_model`` is this adapter's own
        native-name resolution."""
        return harness_shared.resolve_model(self._resolve_one_model, self._model, preferences)

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        """Left-to-right; first entry that resolves wins; unresolvable entries skipped;
        ``None`` when nothing in ``preferences`` resolved — no adapter-default fallback,
        the distinction a multi-harness selection needs. Shared with OpenCode
        (``harness_shared.resolve_model_strict``)."""
        return harness_shared.resolve_model_strict(self._resolve_one_model, preferences)

    def _resolve_one_model(self, entry: str) -> str | None:
        """One preference entry to a native name, or ``None`` if this adapter cannot."""
        if entry.startswith(TIER_PREFIX):
            # Runner config first, adapter built-ins second — an operator's table
            # overrides the shipped tier defaults rather than merging with them.
            return self._model_aliases.get(entry) or _BUILTIN_TIERS.get(entry)
        # A non-namespaced entry is a harness-native name. It may still be aliased (an
        # operator naming their own shorthand), so the table is consulted first.
        if entry in self._model_aliases:
            return self._model_aliases[entry]
        if model_supported(entry, self._supported_models):
            return entry
        return None

    def resolve_effort(self, value: str | None) -> str | None:
        """The authored effort to a native tier, or ``None`` when none was expressed."""
        if value is None:
            return None
        # Config first, so a deployment can both rename the ordinal and reach a native
        # tier outside it (Claude Code's own ``xhigh``).
        aliased = self._effort_aliases.get(value)
        if aliased is not None:
            return aliased
        if value in _EFFORT_ORDINAL:
            return value
        # The knob exists, so an unrecognized value is an authoring mistake rather than a
        # missing capability — logged once and dropped, never a spawn failure.
        if value not in self._unrecognized_efforts:
            self._unrecognized_efforts.add(value)
            _log.info("unrecognized effort value; ignoring", effort=value, known=sorted(_EFFORT_ORDINAL))
        return None

    def resolvable_tier_ids(self) -> tuple[str, ...]:
        """Every tier id this adapter can resolve: the built-ins merged
        with the runner's own ``[models.aliases]`` table, an overridden id appearing
        once — the same override-by-key precedence :meth:`_resolve_one_model` applies.
        Shared with OpenCode (``harness_shared.resolvable_tier_ids``)."""
        return harness_shared.resolvable_tier_ids(_BUILTIN_TIERS, self._model_aliases)

    def supported_models(self) -> tuple[str, ...]:
        """The effective native-name list — the declared one, else the built-in vocabulary — which both
        gates :meth:`_resolve_one_model`'s native branch and is what the capability report advertises."""
        return self._supported_models

    def resolve_compaction_window(self, value: str | None) -> str | None:
        """``"auto"`` or a token-count spelling, else dropped and logged once. A recognition check, not the CLI's
        own 100k-1M range (enforced CLI-side, never re-implemented here)."""
        if value is None:
            return None
        if isinstance(harness_shared.parse_compaction_window(value), harness_shared.CompactionWindow):
            return value
        if value not in self._unrecognized_compaction_windows:
            self._unrecognized_compaction_windows.add(value)
            _log.info("unrecognized compaction window value; ignoring", compaction_window=value)
        return None

    def spawn(
        self,
        envelope: Envelope,
        preamble: WorkerPreamble,
        session_hint: str | None,
        resume_from: str | None = None,
        *,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings,
    ) -> PendingWorkerHandle:
        settings = session_settings
        model, effort, compaction_window = settings.model, settings.effort, settings.compaction_window
        if not preamble.environments:
            raise HarnessSpawnError("spawn requires at least one acquired environment")
        # A resume reuses the original session id in place — forking is opt-in and never
        # passed here — so `session_hint` is irrelevant on that path.
        session_id = resume_from or session_hint or ""
        # The rule's one owner is `SpawnCwd`. `environments` was checked
        # non-empty above, so the fallback is always a real workdir here.
        workdir = SpawnCwd(preamble.workspace_root, preamble.environments[0].workdir).path
        # A worker streams one event per line, so its own stdout file is its execution evidence.
        cmd = [settings.binary, "-p", *_WORKER_OUTPUT_FORMAT]
        # Claude Code does not reliably restore the model on --resume; reassert every
        # request parameter so the continuation keeps the worker's cache identity.
        if model or not resume_from:
            cmd += ["--model", model or settings.default_model]
        if effort:
            cmd += ["--effort", effort]
        if compaction_window:
            cmd += ["--autocompact", compaction_window]
        if resume_from:
            cmd += ["--resume", resume_from]
        elif session_id:
            cmd += ["--session-id", session_id]
        cmd += list(settings.settings_argv)
        cmd += self._launch_permission_args(settings)
        # The preamble is composed in the core; the adapter only concatenates it ahead of
        # the envelope prompt (``bzh:deterministic-shell``).
        cmd.append("\n\n".join(part for part in (settings.prompt_prefix, envelope.prompt or "") if part))

        env = settings.environment.worker(self.identity_env(preamble, envelope.chunk_id, session_id, settings=settings))
        # Injected per-lease files surviving the process; both go through
        # `stdout_target`, empty meaning DEVNULL.
        with (
            stdout_target(preamble.stdout_path) as stdout_file,
            stdout_target(preamble.stderr_path) as stderr_file,
        ):
            try:
                # Deferred — the caller's own `confirm_durable()` (right after ITS durable
                # provisional record lands) is what disarms this launch's parent-death signal.
                launched = self._launcher.launch(
                    cmd,
                    cwd=workdir,
                    env=env,
                    stdout=stdout_file if stdout_file is not None else Stream.DEVNULL,
                    stderr=stderr_file if stderr_file is not None else Stream.DEVNULL,
                    defer_disarm=True,
                )
            except OSError as exc:
                _log.error("harness spawn failed", binary=settings.binary, cwd=workdir, detail=str(exc))
                raise HarnessSpawnError(f"failed to spawn {settings.binary} in {workdir}: {exc}") from exc

        _log.info("spawned worker", binary=settings.binary, pid=launched.pid, session_id=session_id, cwd=workdir)
        # Already identified — phase two is instant. Left armed: `Spawner.spawn`
        # calls `confirm_durable()` right after its own durable provisional record lands.
        return WorkerHandle(
            session_id=session_id,
            pid=launched.pid,
            process_start_time=launched.process_start_time,
            pgid=launched.pgid,
            confirm_durable=launched.confirm_durable,
        )

    def honors_session_hint(self) -> bool:
        return True

    def judge(
        self,
        session_cwd: str,
        session_id: str,
        judgement_prompt: str,
        output_path: str,
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        effort: str | None = None,
        model: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings,
    ) -> WorkerHandle:
        settings = session_settings
        model, effort, compaction_window = settings.model, settings.effort, settings.compaction_window
        if not output_path:
            raise HarnessSpawnError("judge requires an output path — a detached verdict is unrecoverable without one")
        cmd = [settings.binary, "-p", "--output-format", "json", "--resume", session_id]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        if compaction_window:
            cmd += ["--autocompact", compaction_window]
        # Prefix parity with `resume_with_message` — pinned by
        # `test_judge_prefix_matches_resume_with_messages_settings_and_effort`.
        cmd += list(settings.settings_argv)
        cmd += self._launch_permission_args(settings)
        cmd.append(judgement_prompt)
        env = settings.environment.worker(
            self.identity_env(preamble, chunk_id, session_id, elicitation=True, settings=settings)
            if preamble is not None
            else {}
        )
        # Detached: the reply lands in `output_path`, never a pipe this
        # call waits on — the collect half reads it back once the process has exited.
        try:
            with open(output_path, "wb") as stdout_file:
                # Deferred — the caller's own `confirm_durable()` (right after ITS durable
                # `record_elicitation_started`/`record_elicitation_relaunch` lands) disarms it.
                launched = self._launcher.launch(
                    cmd, cwd=session_cwd, env=env, stdout=stdout_file, stderr=Stream.DEVNULL, defer_disarm=True
                )
        except OSError as exc:
            _log.error("elicitation launch failed", binary=settings.binary, cwd=session_cwd, detail=str(exc))
            raise HarnessSpawnError(f"failed to launch {settings.binary} in {session_cwd}: {exc}") from exc
        _log.info(
            "elicitation launched", binary=settings.binary, pid=launched.pid, session_id=session_id, cwd=session_cwd
        )
        # Left armed — `Judgement._elicit`/`_relaunch` call `confirm_durable()` right after
        # THEIR OWN durable `record_elicitation_started`/`record_elicitation_relaunch` lands.
        return WorkerHandle(
            session_id=session_id,
            pid=launched.pid,
            process_start_time=launched.process_start_time,
            pgid=launched.pgid,
            confirm_durable=launched.confirm_durable,
        )

    def resume_with_message(
        self,
        session_cwd: str,
        session_id: str,
        message: str,
        stdout_path: str = "",
        *,
        preamble: WorkerPreamble | None = None,
        chunk_id: str = "",
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        session_settings: SessionSettings,
    ) -> ResumeHandle:
        settings = session_settings
        model, effort, compaction_window = settings.model, settings.effort, settings.compaction_window
        cmd = [settings.binary, "-p", *_WORKER_OUTPUT_FORMAT, "--resume", session_id]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
        if compaction_window:
            cmd += ["--autocompact", compaction_window]
        # Re-attach the worker hooks: this re-enters a long-lived session that later exits
        # on its own, and a resume does not carry the original spawn's `--settings`.
        cmd += list(settings.settings_argv)
        cmd += self._launch_permission_args(settings)
        cmd.append(message)
        # Re-supply the per-lease identity: a resume inherits none of the spawn env, and
        # the token plaintext is never persisted, so the caller re-mints it.
        env = settings.environment.worker(
            self.identity_env(preamble, chunk_id, session_id, settings=settings) if preamble is not None else {}
        )
        # Injected per-lease file; unset inherits the runner's own.
        # Deferred like spawn/judge.
        with stdout_target(stdout_path) as stdout_file:
            launched = self._launcher.launch(
                cmd,
                cwd=session_cwd,
                env=env,
                stdout=stdout_file if stdout_file is not None else Stream.INHERIT,
                stderr=Stream.INHERIT,
                defer_disarm=True,
            )
        # `launched.pgid` is the launcher's own recorded group — carried to the
        # caller rather than left for it to assume `pgid == pid`.
        return ResumeHandle(
            pid=launched.pid,
            pgid=launched.pgid,
            process_start_time=launched.process_start_time,
            confirm_durable=launched.confirm_durable,
        )

    def settings_args(self) -> list[str]:
        """The one owner of the settings argv shared by spawn, judge, and resume: the bundle's
        composed ``--settings`` plus the companion flags present, else the runner's own hook
        file."""
        if self._bundle is not None:
            return self._bundle.argv()
        return ["--settings", self._settings_path] if self._settings_path else []

    @staticmethod
    def _launch_permission_args(settings: SessionSettings) -> list[str]:
        if settings.permission_override is not None:
            return ["--permission-mode", settings.permission_override] if settings.permission_override else []
        args = ["--permission-mode", PERMISSION_MODES[settings.autonomy]]
        if settings.autonomy is Autonomy.Normal:
            args += ["--permission-prompts", "none"]
        return args

    def _permission_args(self, *, attended: bool = False) -> list[str]:
        """The one owner of the permission argv: the legacy override when set, else the
        mapped autonomy. ``--permission-prompts none`` denies anything that would prompt, so
        it rides only the unattended ``Normal`` mapping — an attended takeover has an operator
        to answer."""
        if self._permission_override is not None:
            return ["--permission-mode", self._permission_override] if self._permission_override else []
        args = ["--permission-mode", PERMISSION_MODES[self._autonomy]]
        if self._autonomy is Autonomy.Normal and not attended:
            args += ["--permission-prompts", "none"]
        return args

    def resume_command(
        self,
        session_cwd: str,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        attended: bool = False,
    ) -> str:
        # Asserted only for the ATTENDED composition: the unattended string is
        # run in a bare terminal, so it stays at the interactive permission default.
        flags = "".join(f" --{name} {value}" for name, value in (("model", model), ("effort", effort)) if value)
        if attended:
            flags += "".join(f" {arg}" for arg in self._permission_args(attended=True))
        return f"cd {session_cwd} && {self._binary} --resume {session_id}{flags}"

    def parse_verdict(self, output: str) -> str | None:
        return harness_shared.find_choice_verdict(self._result_text(output))

    def has_usable_output(self, output: str) -> bool:
        return ResultEnvelope.of(output) is not None

    def parse_assessment(self, output: str) -> str:
        """The reply text following ``</Choice>`` — the worker's prose assessment."""
        return harness_shared.text_after_choice_close(self._result_text(output)) or ""

    def needs_usage_transcript(self, output: str, *, model: str | None = None) -> bool:
        # The envelope's own shape decides it, independent of `model`: a
        # missing top-level model is a gap this binding has no per-session default for.
        del model
        envelope = ResultEnvelope.of(output)
        if envelope is None or envelope.usage is None or envelope.model:
            return False
        breakdown = envelope.fields.get("modelUsage")
        return not isinstance(breakdown, dict) or len(breakdown) != 1

    def parse_usage(
        self,
        output: str,
        kind: UsageKind,
        *,
        model: str | None = None,
        transcript_lines: Sequence[str] = (),
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample | None:
        del invocation_start, invocation_end
        envelope = ResultEnvelope.of(output)
        if envelope is None or envelope.usage is None:
            return None
        usage = envelope.usage
        observed: str | None = envelope.model
        # The result envelope commonly has no top-level model. The invocation's own
        # assistant records identify its model even when modelUsage includes earlier turns.
        for raw_line in transcript_lines:
            try:
                record = decode_json(raw_line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(record, dict)
                and record.get("type") == "assistant"
                and not record.get("isApiErrorMessage")
                and not record.get("isSidechain")
            ):
                message = record.get("message")
                record_model = message.get("model") if isinstance(message, dict) else None
                if isinstance(record_model, str) and record_model != "<synthetic>":
                    observed = record_model
        if observed is None:
            breakdown = envelope.fields.get("modelUsage")
            if isinstance(breakdown, dict) and len(breakdown) == 1:
                observed = next(iter(breakdown))
        if model and observed and not _matches_model(model, observed):
            _log.warning(
                "harness usage model differs from session model", expected_model=model, observed_model=observed
            )
        if observed is None:
            _log.warning("harness usage model unavailable", expected_model=model, kind=kind)
        return UsageSample(
            kind=kind,
            model=observed or "unknown",
            input_tokens=_as_int(usage.get("input_tokens")),
            output_tokens=_as_int(usage.get("output_tokens")),
            cache_read_tokens=_as_int(usage.get("cache_read_input_tokens")),
            cache_create_tokens=_as_int(usage.get("cache_creation_input_tokens")),
            cost_usd=envelope.cost_usd,
            cost_scope_tokens=envelope.cost_scope_tokens,
        )

    def sum_transcript_usage(
        self,
        lines: Sequence[str],
        kind: UsageKind,
        *,
        model: str | None = None,
        observed: str | None = None,
        invocation_start: datetime | None = None,
        invocation_end: datetime | None = None,
    ) -> UsageSample:
        del invocation_start, invocation_end
        input_tokens = output_tokens = cache_read_tokens = cache_create_tokens = 0
        # A reply carrying several content blocks is written as several records that each
        # repeat their message's ONE usage, so summing per record overcounts (measured 1.7x
        # against the billed figure on a long session). Every field here is per-message.
        counted: set[str] = set()
        for raw_line in lines:
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                record = decode_json(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            message_id = message.get("id")
            if isinstance(message_id, str) and message_id:
                if message_id in counted:
                    continue
                counted.add(message_id)
            # An id-less record cannot be collapsed, so it is counted — an unidentifiable
            # message is more likely one message than a repeat of the last.
            input_tokens += _as_int(usage.get("input_tokens"))
            output_tokens += _as_int(usage.get("output_tokens"))
            cache_read_tokens += _as_int(usage.get("cache_read_input_tokens"))
            cache_create_tokens += _as_int(usage.get("cache_creation_input_tokens"))
        resolved = observed if observed is not None else self.observed_model(lines)
        if model and resolved and not _matches_model(model, resolved):
            _log.warning(
                "harness usage model differs from session model", expected_model=model, observed_model=resolved
            )
        if resolved is None:
            _log.warning("harness usage model unavailable", expected_model=model, kind=kind)
        return UsageSample(
            kind=kind,
            # Never the passed-in or configured default: `"unknown"` lets a
            # caller tell "observed nothing" apart from "observed the fallback" — the same
            # `observed_model` derives, so the two never drift.
            model=resolved or "unknown",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_create_tokens=cache_create_tokens,
            cost_usd=None,
        )

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        del model
        # Every invocation kind passes the stamped effort as `--effort` when one is set.
        return effort or None

    def observed_model(self, lines: Sequence[str]) -> str | None:
        # The last assistant record's own `message.model` — `None` when no record ever
        # names one. Skipped rather than read as observed: a synthetic `isApiErrorMessage`
        # record (a rate-limit or provider-overload placeholder) or a
        # `"<synthetic>"` model literal, neither of which ever names a model that actually
        # ran; and a sidechain (subagent) record, which names a different session's model
        # than the one this generation's own usage is attributed to.
        observed: str | None = None
        for raw_line in lines:
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                record = decode_json(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            if record.get("isApiErrorMessage") is True or record.get("isSidechain"):
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            record_model = message.get("model")
            if isinstance(record_model, str) and record_model and record_model != "<synthetic>":
                observed = record_model
        return observed

    def classify_usage_limit(self, output: str, lines: Sequence[str], now: datetime) -> UsageLimit | None:
        # The signal is the synthetic transcript record, never `output`:
        # a limited invocation's own stdout carries no result envelope to read `is_error`
        # off in the first place, so corroborating against it would only narrow, never help.
        del output
        for raw_line in lines:
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                record = decode_json(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            if record.get("isApiErrorMessage") is not True or record.get("error") != "rate_limit":
                continue
            text = self._api_error_text(record)
            return UsageLimit(resets_at=self._parse_rate_limit_reset(text, now), detail=text or "rate_limit")
        return None

    def classify_provider_overload(self, output: str, lines: Sequence[str]) -> ProviderOverload | None:
        # Only the LAST assistant record in the range decides: a relaunched
        # judge reuses its first judge boundary, so its own range can hold an earlier
        # overload record followed by a real reply — that generation completed, it did not
        # overload. `output`'s `-p` envelope shape on a 529 is unobserved, so it plays no
        # part here, mirroring `classify_usage_limit`.
        del output
        last_assistant: JsonObject | None = None
        for raw_line in lines:
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                record = decode_json(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("type") == "assistant":
                last_assistant = record
        if last_assistant is None:
            return None
        if last_assistant.get("isApiErrorMessage") is not True or last_assistant.get("error") != "server_error":
            return None
        text = self._api_error_text(last_assistant)
        if not _OVERLOAD_TEXT_RE.search(text):
            return None
        return ProviderOverload(detail=text or "server_error")

    @staticmethod
    def _api_error_text(record: Mapping[str, JsonValue]) -> str:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return ""
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    return text
        return ""

    @staticmethod
    def _parse_rate_limit_reset(text: str, now: datetime) -> datetime | None:
        """The next occurrence of the reported clock time in its own IANA zone, after
        ``now`` — never a raise: an unrecognized zone or an unparseable message both
        return ``None``, which the caller falls back on rather than guesses past."""
        match = _RATE_LIMIT_RESET_RE.search(text)
        if match is None:
            return None
        hour_str, minute_str, meridiem, zone_name = match.groups()
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError):
            return None
        hour = int(hour_str) % 12
        if meridiem.lower() == "pm":
            hour += 12
        local_now = now.astimezone(zone)
        candidate = local_now.replace(hour=hour, minute=int(minute_str), second=0, microsecond=0)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        # `now` is always UTC (``bzh:injected-clock``); the reply matches its own tzinfo.
        return candidate.astimezone(now.tzinfo)

    def observe_execution(self, request: ExecutionObservationRequest) -> ExecutionObservation:
        """Read off the generation's own ``stream-json`` stdout: one stat and a bounded head and tail."""
        return observe_stream(read_stream_snapshot(request.stdout_path), request.now)

    def transcript_source(self) -> IHarnessTranscriptSource:
        return self._transcript_source

    # --- plumbing -----------------------------------------------------------

    @staticmethod
    def _result_text(output: str) -> str:
        """The assistant's final message: the ``result`` field of the JSON envelope, else raw."""
        envelope = ResultEnvelope.of(output)
        return envelope.result if envelope is not None else output

    def orphan(self, session_id: str) -> None:
        """A no-op: the worker owns its turn's processes, so killing it stopped the turn."""
        del session_id

    def reconcile(self, session_ids: Sequence[str]) -> int:
        """A no-op: a worker that owned its turn's processes took the turn with it when it died."""
        del session_ids
        return 0

    def identity_env(
        self,
        preamble: WorkerPreamble,
        chunk_id: str,
        session_id: str,
        *,
        elicitation: bool = False,
        settings: SessionSettings | None = None,
    ) -> dict[str, str]:
        """The child env carrying this lease's worker identity: the allowlist plus the
        ``BLIZZARD_*`` vars a worker's CLI and its hooks read to reach the runner for
        this lease. ``spawn``, ``resume_with_message``, and a takeover (via the seam)
        all build from this, so a daemon resume is as fully identified as a
        fresh one — ``--resume`` does not inherit the original spawn env."""
        env = harness_shared.build_identity_env(
            preamble,
            chunk_id,
            session_id,
            settings.environment if settings is not None else self._worker_env,
            elicitation=elicitation,
        )
        if preamble.lease_token:
            env.update(
                telemetry.captured_env(
                    (settings.telemetry if settings is not None else self._harness_telemetry).captured(),
                    preamble.local_api_url,
                    preamble.lease_token,
                )
            )
        return env

    def spawn_env(self, envelope: Envelope, preamble: WorkerPreamble, session_id: str) -> dict[str, str]:
        return self.identity_env(preamble, envelope.chunk_id, session_id)


_harness_adapter_conforms: type[IHarnessAdapter] = ClaudeCodeAdapter
