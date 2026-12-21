"""The OpenCode 2 adapter binding (``bzh:pluggable-seams``): every spawn, resume, judgement, and nudge launches one
``winter-fleet runner opencode drive`` worker against the operator's managed service, and every verdict, usage figure,
and limit is read from that driver's own result, never OpenCode's output."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.ids import Id
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.model_support import model_supported
from winter_fleet.foundation.node_steps import TIER_PREFIX
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.harness import harness_shared
from winter_fleet.runner.harness.adapter import (
    HarnessSpawnError,
    HarnessVersionChangedError,
    IHarnessAdapter,
    ResumeHandle,
    WorkerHandle,
    WorkerPreamble,
)
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.binding_selection import IVersionProbe
from winter_fleet.runner.harness.internal.stdout_target import stdout_target
from winter_fleet.runner.harness.json_value import decode_json
from winter_fleet.runner.harness.observation import ExecutionObservation, ExecutionObservationRequest
from winter_fleet.runner.harness.opencode.section import OPENCODE_CONFIG_VARIABLES, OPENCODE_HARNESS_ID
from winter_fleet.runner.harness.opencode_v2.attend import DEFAULT_OPENCODE_BINARY, model_option
from winter_fleet.runner.harness.opencode_v2.client import ModelReference
from winter_fleet.runner.harness.opencode_v2.errors import ErrorKind
from winter_fleet.runner.harness.opencode_v2.execution import IExecutionObserver
from winter_fleet.runner.harness.opencode_v2.orphan import ISessionOrphaner
from winter_fleet.runner.harness.opencode_v2.price_catalog import IOpenCodeTwoPriceCatalog, OpenCodeTwoModelPrice
from winter_fleet.runner.harness.opencode_v2.request import DriveKind, DriveRequest, write_request
from winter_fleet.runner.harness.opencode_v2.result import DriverResult, parse_result
from winter_fleet.runner.harness.opencode_v2.service import IServiceKeeper, ServiceUnavailableError
from winter_fleet.runner.harness.opencode_v2.shapes import (
    STEP_TYPES,
    Message,
    OpenCodeTwoShapeError,
    Tokens,
    parse_message,
)
from winter_fleet.runner.harness.opencode_v2.version import (
    ADMITTED_OPENCODE_V2_RANGE_TEXT,
    normalize_opencode_v2_version,
)
from winter_fleet.runner.harness.opencode_v2.version_hold import VersionHold
from winter_fleet.runner.harness.overload import ProviderOverload
from winter_fleet.runner.harness.process_launch import IProcessLauncher, LaunchedProcess
from winter_fleet.runner.harness.session_settings import SessionSettings
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource
from winter_fleet.runner.harness.usage import UsageLimit, UsageSample
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.child_processes import Stream

_log = get_logger("winter_fleet.runner.harness")

SESSION_ID_PREFIX = "ses"
DEFAULT_SUPPORTED_MODELS: tuple[str, ...] = ("*/*",)
_EFFORT_ORDINAL = frozenset({"low", "medium", "high", "max"})


def window_tokens(window: str | None) -> int | None:
    """A resolved compaction window in tokens; ``None`` for ``auto`` or none, which leave the operator's own."""
    parsed = harness_shared.parse_compaction_window(window)
    return parsed.tokens if isinstance(parsed, harness_shared.CompactionWindow) else None


class OpenCodeTwoAdapter:
    """The OpenCode 2 binding. Dumb: composes driver launches and reads driver results, never decides. It mints each
    session's id itself, so a fresh spawn is identified at launch and ignores the runner's hint."""

    def __init__(
        self,
        *,
        runner_id: str,
        worker_env: AllowlistedEnv,
        launcher: IProcessLauncher,
        keeper: IServiceKeeper,
        versions: IVersionProbe,
        hold: VersionHold,
        request_dir: Path,
        clock: IClock,
        transcript_source: IHarnessTranscriptSource,
        orphaner: ISessionOrphaner,
        observer: IExecutionObserver,
        binary: str = DEFAULT_OPENCODE_BINARY,
        driver_command: Sequence[str] = ("winter-fleet",),
        model: str = "",
        agent: str | None = None,
        model_aliases: Sequence[tuple[str, str]] = (),
        effort_aliases: Sequence[tuple[str, str]] = (),
        supported_models: Sequence[str] | None = None,
        autonomy: Autonomy = Autonomy.Dangerous,
        price_catalog: IOpenCodeTwoPriceCatalog | None = None,
        transcript_root: str = "",
        bundle_path: str | None = None,
    ) -> None:
        self._runner_id = runner_id
        self._transcript_root = transcript_root
        self._bundle_path = bundle_path
        self._worker_env = worker_env
        self._launcher = launcher
        self._keeper = keeper
        self._versions = versions
        self._hold = hold
        self._request_dir = request_dir
        self._clock = clock
        self._binary = binary
        self._driver_command = tuple(driver_command)
        self._model = model
        self._agent = agent
        self._model_aliases = dict(model_aliases)
        self._effort_aliases = dict(effort_aliases)
        self._supported_models = DEFAULT_SUPPORTED_MODELS if supported_models is None else tuple(supported_models)
        self._autonomy = autonomy
        self._transcript_source = transcript_source
        self._price_catalog = price_catalog
        self._orphaner = orphaner
        self._observer = observer
        self._unrecognized_compaction_windows: set[str] = set()

        # The version launches are held to: the one last observed, which is the one the runner advertises.
        self._advertised: str | None = None

    @property
    def autonomy(self) -> Autonomy:
        return self._autonomy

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
            environment=harness_shared.captured_environment(self._worker_env),
            runner_id=self._runner_id,
            harness_id=OPENCODE_HARNESS_ID,
            home_environment_keys=OPENCODE_CONFIG_VARIABLES,
            transcript_root=self._transcript_root,
            bundle_path=self._bundle_path,
            driver_command=self._driver_command,
            agent=self._agent,
            model_aliases=tuple(self._model_aliases.items()),
            effort_aliases=tuple(self._effort_aliases.items()),
            supported_models=self._supported_models,
            prompt_prefix=prompt_prefix,
        )

    def observe_version(self) -> str | None:
        """The answering service's version, which the runner advertises and records; with none answering, the
        binary's, whose service the next launch starts."""
        identity = self._keeper.answering()
        raw = identity.version if identity is not None else self._versions.observe_version(self._binary)
        version = normalize_opencode_v2_version(raw) or raw
        self._hold.observe(version)
        self._advertised = version
        return version

    # -- model resolution -------------------------------------------------------------------------------------------

    def resolve_model(self, preferences: Sequence[str]) -> str:
        return harness_shared.resolve_model(
            self._resolve_one_model,
            self._model,
            preferences,
            fallback_label=self._model or "(opencode's own configured default)",
        )

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        return harness_shared.resolve_model_strict(self._resolve_one_model, preferences)

    def _resolve_one_model(self, entry: str) -> str | None:
        if entry.startswith(TIER_PREFIX):
            return self._model_aliases.get(entry)
        if entry in self._model_aliases:
            return self._model_aliases[entry]
        if not model_supported(entry, self._supported_models) or ModelReference.parse(entry) is None:
            return None
        return entry

    def resolve_effort(self, value: str | None) -> str | None:
        if value is None:
            return None
        aliased = self._effort_aliases.get(value)
        if aliased is not None:
            return aliased
        return value if value in _EFFORT_ORDINAL else None

    def resolve_compaction_window(self, value: str | None) -> str | None:
        if value is None:
            return None
        if isinstance(harness_shared.parse_compaction_window(value), harness_shared.CompactionWindow):
            return value
        if value not in self._unrecognized_compaction_windows:
            self._unrecognized_compaction_windows.add(value)
            _log.info("unrecognized compaction window; ignoring", compaction_window=value)
        return None

    def resolvable_tier_ids(self) -> tuple[str, ...]:
        return harness_shared.resolvable_tier_ids({}, self._model_aliases)

    def supported_models(self) -> tuple[str, ...]:
        return self._supported_models

    def _reference(self, model: str | None, effort: str | None) -> ModelReference | None:
        return ModelReference.parse(model or self._model or "", effort)

    # -- launching --------------------------------------------------------------------------------------------------

    def honors_session_hint(self) -> bool:
        return False

    def identity_env(
        self,
        preamble: WorkerPreamble,
        chunk_id: str,
        session_id: str,
        *,
        elicitation: bool = False,
        settings: SessionSettings | None = None,
    ) -> dict[str, str]:
        return harness_shared.build_identity_env(
            preamble,
            chunk_id,
            session_id,
            settings.environment if settings is not None else self._worker_env,
            elicitation=elicitation,
        )

    def _launch(
        self,
        request: DriveRequest,
        env: dict[str, str],
        stdout_path: str,
        stderr_path: str,
        settings: SessionSettings,
        *,
        stdout_mode: str = "ab",
    ) -> LaunchedProcess:
        """Write ``request`` and launch its driver, deferred until the caller's durable record lands. Every failure
        before the driver exists is the seam's :class:`HarnessSpawnError`."""
        try:
            identity = self._keeper.ensure()
        except ServiceUnavailableError as exc:
            raise HarnessSpawnError(f"no OpenCode service to drive the turn on: {exc}") from exc
        self._hold_to_advertised(normalize_opencode_v2_version(identity.version) or identity.version)
        try:
            path = write_request(self._request_dir, request)
        except OSError as exc:
            raise HarnessSpawnError(f"cannot write the OpenCode 2 drive request: {exc}") from exc
        argv = _driver_argv(settings.driver_command, "drive", "--request", str(path))
        try:
            with (
                stdout_target(stdout_path, mode=stdout_mode) as stdout_file,
                stdout_target(stderr_path) as stderr_file,
            ):
                launched = self._launcher.launch(
                    argv,
                    cwd=request.directory,
                    env=settings.environment.worker(env),
                    stdout=stdout_file if stdout_file is not None else Stream.INHERIT,
                    stderr=stderr_file if stderr_file is not None else Stream.DEVNULL,
                    defer_disarm=True,
                )
        except OSError as exc:
            path.unlink(missing_ok=True)
            if isinstance(exc, FileNotFoundError) and exc.filename == argv[0]:
                raise HarnessSpawnError(
                    f"the OpenCode 2 driver {argv[0]} is not installed; reinstall winter-fleet beside the runner"
                ) from exc
            raise HarnessSpawnError(f"failed to launch the OpenCode 2 driver in {request.directory}: {exc}") from exc
        _log.info("launched opencode driver", kind=request.kind.value, session_id=request.session_id, pid=launched.pid)
        return launched

    def _hold_to_advertised(self, version: str) -> None:
        """Refuse a launch on a service whose version is not the one the runner advertised, which the next
        observation advertises afresh; any launch once a version outside the range was seen is refused for good."""
        self._hold.observe(version)
        if self._hold.foreign is not None:
            raise HarnessVersionChangedError(
                f"the OpenCode service reported version {self._hold.foreign}, outside"
                f" {ADMITTED_OPENCODE_V2_RANGE_TEXT}; restart the runner to take it up"
            )
        if self._advertised is not None and self._advertised != version:
            raise HarnessVersionChangedError(
                f"the OpenCode service now reports version {version}, not {self._advertised}"
            )

    def _request(
        self,
        kind: DriveKind,
        session_id: str,
        directory: str,
        prompt: str,
        lease_id: str,
        model: str | None,
        effort: str | None,
        compaction_window: str | None,
        settings: SessionSettings,
    ) -> DriveRequest:
        return DriveRequest(
            kind=kind,
            session_id=session_id,
            directory=directory,
            prompt=prompt,
            runner_id=settings.runner_id,
            lease_id=lease_id,
            autonomy=settings.autonomy,
            model=ModelReference.parse(model or settings.default_model or "", effort),
            agent=settings.agent,
            compaction_tokens=window_tokens(compaction_window),
        )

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
    ) -> WorkerHandle:
        settings = session_settings
        model, effort, compaction_window = settings.model, settings.effort, settings.compaction_window
        del session_hint  # the binding mints its own ids
        if not preamble.environments:
            raise HarnessSpawnError("spawn requires at least one acquired environment")
        directory = SpawnCwd(preamble.workspace_root, preamble.environments[0].workdir).path
        if not directory:
            raise HarnessSpawnError("spawn has no working directory")
        session_id = resume_from or Id.mint(SESSION_ID_PREFIX, self._clock).value
        prompt = "\n\n".join(part for part in (settings.prompt_prefix, envelope.prompt or "") if part)
        kind = DriveKind.RESUME if resume_from else DriveKind.SPAWN
        request = self._request(
            kind, session_id, directory, prompt, preamble.lease_id, model, effort, compaction_window, settings
        )
        env = self.identity_env(preamble, envelope.chunk_id, session_id, settings=settings)
        launched = self._launch(request, env, preamble.stdout_path, preamble.stderr_path, settings)
        return WorkerHandle(
            session_id=session_id,
            pid=launched.pid,
            process_start_time=launched.process_start_time,
            pgid=launched.pgid,
            confirm_durable=launched.confirm_durable,
        )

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
        lease_id = preamble.lease_id if preamble is not None else ""
        request = self._request(
            DriveKind.JUDGE,
            session_id,
            session_cwd,
            judgement_prompt,
            lease_id,
            model,
            effort,
            compaction_window,
            settings,
        )
        env = (
            self.identity_env(preamble, chunk_id, session_id, elicitation=True, settings=settings)
            if preamble is not None
            else settings.environment.variables
        )
        launched = self._launch(request, env, output_path, "", settings, stdout_mode="wb")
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
        lease_id = preamble.lease_id if preamble is not None else ""
        request = self._request(
            DriveKind.NUDGE, session_id, session_cwd, message, lease_id, model, effort, compaction_window, settings
        )
        env = (
            self.identity_env(preamble, chunk_id, session_id, settings=settings)
            if preamble is not None
            else settings.environment.variables
        )
        launched = self._launch(request, env, stdout_path, "", settings)
        return ResumeHandle(
            pid=launched.pid,
            pgid=launched.pgid,
            process_start_time=launched.process_start_time,
            confirm_durable=launched.confirm_durable,
        )

    def orphan(self, session_id: str) -> None:
        """Interrupt the session tree a killed driver left running; best effort, bounded, and never starting a
        service."""
        self._orphaner.orphan(session_id)

    def reconcile(self, session_ids: Sequence[str]) -> int:
        """Interrupt each session tree still running on the service after its driver died with the daemon, and return
        how many ran; best effort, each bounded, and never starting a service."""
        return sum(self._orphaner.orphan(session_id) for session_id in session_ids)

    def resume_command(
        self,
        session_cwd: str,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        attended: bool = False,
    ) -> str:
        # Pasted or exec'd, takeover goes through `attend`: the tree is stopped, the rules swapped, and the stamped
        # model reasserted first. The TUI switches the agent to its own; the next driven resume restores the lease's.
        del attended
        argv = _driver_argv(self._driver_command, "attend", session_id)
        reference = self._reference(model, effort)
        if reference is not None:
            argv += ["--model", model_option(reference)]
        if self._binary != DEFAULT_OPENCODE_BINARY:
            argv += ["--opencode", self._binary]
        return f"cd {shlex.quote(session_cwd)} && {shlex.join(argv)}"

    # -- reading the driver's result --------------------------------------------------------------------------------

    @staticmethod
    def _result(output: str) -> DriverResult | None:
        return parse_result(output)

    def parse_verdict(self, output: str) -> str | None:
        result = self._result(output)
        return None if result is None else harness_shared.find_choice_verdict(result.text)

    def has_usable_output(self, output: str) -> bool:
        return self._result(output) is not None

    def parse_assessment(self, output: str) -> str:
        result = self._result(output)
        if result is None:
            return ""
        after_close = harness_shared.text_after_choice_close(result.text)
        if after_close is not None:
            return after_close
        return result.error.message if result.error is not None else ""

    def needs_usage_transcript(self, output: str, *, model: str | None = None) -> bool:
        del output, model  # every step in the driver's result names the model that ran it
        return False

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
        """The root's and every descendant's steps this invocation ran, summed; reasoning folds into output, and a
        zero cost reads as unreported, as a subscription reports it."""
        del transcript_lines, invocation_start, invocation_end
        result = self._result(output)
        if result is None or not result.steps:
            return None
        steps = result.steps
        costs = [step.cost for step in steps if step.cost]
        estimate = self._estimate_unbilled([(_split_model(step.model), step.tokens, step.cost) for step in steps])
        return UsageSample(
            kind=kind,
            model=result.root_model() or model or self._model or "unknown",
            input_tokens=sum(step.tokens.input for step in steps),
            output_tokens=sum(step.tokens.output + step.tokens.reasoning for step in steps),
            cache_read_tokens=sum(step.tokens.cache_read for step in steps),
            cache_create_tokens=sum(step.tokens.cache_write for step in steps),
            cost_usd=sum(costs) if costs else None,
            estimated_cost_usd=estimate,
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
        """Every step the transcript's records carry, the root's and each descendant's, summed as the driver's
        result is; what a killed driver never reported is recovered from them."""
        del invocation_start, invocation_end
        steps = [step for _, step in _transcript_steps(lines)]
        costs = [step.cost for step in steps if step.cost]
        estimate = self._estimate_unbilled(
            [
                (
                    None if step.model is None else (step.model.provider_id, step.model.id),
                    step.tokens or Tokens(),
                    step.cost or 0.0,
                )
                for step in steps
            ]
        )
        return UsageSample(
            kind=kind,
            model=observed or self.observed_model(lines) or model or self._model or "unknown",
            input_tokens=sum(step.tokens.input for step in steps if step.tokens),
            output_tokens=sum(step.tokens.output + step.tokens.reasoning for step in steps if step.tokens),
            cache_read_tokens=sum(step.tokens.cache_read for step in steps if step.tokens),
            cache_create_tokens=sum(step.tokens.cache_write for step in steps if step.tokens),
            cost_usd=sum(costs) if costs else None,
            estimated_cost_usd=estimate,
        )

    def _estimate_unbilled(self, steps: Sequence[tuple[tuple[str, str] | None, Tokens, float]]) -> float | None:
        """The summed estimate of every zero-cost step at its own ``(provider, model)``; ``None`` with no catalog,
        no zero-cost step, or any such step unpriceable. A step naming no model is unpriceable."""
        unbilled = [(reference, tokens) for reference, tokens, cost in steps if not cost]
        if self._price_catalog is None or not unbilled:
            return None
        prices: dict[tuple[str, str], OpenCodeTwoModelPrice | None] = {}
        total = 0.0
        for reference, tokens in unbilled:
            if reference is None:
                return None
            if reference not in prices:
                prices[reference] = self._price_catalog.price_for(*reference)
            price = prices[reference]
            amount = None if price is None else price.estimate(tokens)
            if amount is None:
                return None
            total += amount
        return total

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        """The variant the launch's own model reference carries: none when no model resolves, since the effort
        rides only inside that reference."""
        reference = self._reference(model, effort or None)
        return None if reference is None else reference.variant

    def observed_model(self, lines: Sequence[str]) -> str | None:
        """The model the newest root step in the records ran."""
        for root, step in reversed(_transcript_steps(lines)):
            if root and step.model is not None:
                return f"{step.model.provider_id}/{step.model.id}"
        return None

    def observe_execution(self, request: ExecutionObservationRequest) -> ExecutionObservation:
        """The registered service's live answer for the lease's own session tree; the generation is not asked, since
        every generation of a lease drives the one session it was identified by."""
        return self._observer.observe(request.session.session_id, request.now)

    def transcript_source(self) -> IHarnessTranscriptSource:
        return self._transcript_source

    def classify_usage_limit(self, output: str, lines: Sequence[str], now: datetime) -> UsageLimit | None:
        del lines
        result = self._result(output)
        error = None if result is None else result.error
        if error is None or error.kind is not ErrorKind.USAGE_LIMIT:
            return None
        resets_at = None if error.retry_after_ms is None else now + timedelta(milliseconds=error.retry_after_ms)
        return UsageLimit(resets_at=resets_at, detail=error.message)

    def classify_provider_overload(self, output: str, lines: Sequence[str]) -> ProviderOverload | None:
        del lines
        result = self._result(output)
        error = None if result is None else result.error
        if error is None or error.kind is not ErrorKind.OVERLOAD:
            return None
        return ProviderOverload(detail=error.message)


def _driver_argv(driver_command: Sequence[str], verb: str, *args: str) -> list[str]:
    """One ``winter-fleet runner opencode <verb>`` invocation, for both the driven and the attended path."""
    return [*driver_command, "runner", "opencode", verb, *args]


def _split_model(model: str | None) -> tuple[str, str] | None:
    """A driver-result step's ``provider/model`` split at the first ``/``; ``None`` when it does not name both."""
    if model is None:
        return None
    provider, separator, name = model.partition("/")
    return (provider, name) if separator and provider and name else None


def _transcript_steps(lines: Sequence[str]) -> list[tuple[bool, Message]]:
    """Each step a raw transcript record carries, and whether it is the root's; unreadable records skip."""
    steps: list[tuple[bool, Message]] = []
    for line in lines:
        try:
            record = decode_json(line)
            if not isinstance(record, dict) or not isinstance(raw := record.get("message"), dict):
                continue
            if raw.get("type") not in STEP_TYPES:
                continue
            message = parse_message(raw)
        except (ValueError, OpenCodeTwoShapeError):
            continue
        if message.tokens is not None:
            steps.append((record.get("parent") is None, message))
    return steps


_harness_adapter_conforms: type[IHarnessAdapter] = OpenCodeTwoAdapter

__all__ = ["SESSION_ID_PREFIX", "OpenCodeTwoAdapter", "window_tokens"]
