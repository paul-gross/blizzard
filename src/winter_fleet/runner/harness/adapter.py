"""The coding-harness adapter seam.

Four operations cover every headless-run + persisted-session + resume harness: ``spawn``,
``resume_with_message``, ``resume_command``, and ``parse_verdict``, plus usage translation
and the transcript source. Provider subscription sampling is a separate, provider-selected
seam. Adapters stay dumb (``bzh:deterministic-shell``): they never decide."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from packaging.specifiers import SpecifierSet

from winter_fleet.foundation.config_keys import NUMBER, ConfigKey, Lifetime
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.usage_kind import UsageKind
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.health import DeclaredDegradation
from winter_fleet.runner.harness.overload import ProviderOverload
from winter_fleet.runner.harness.session_settings import SessionSettings
from winter_fleet.runner.harness.transcript import IHarnessTranscriptSource
from winter_fleet.runner.harness.usage import UsageLimit, UsageSample
from winter_fleet.runner.node_steps.envelope import Envelope

#: How long a fresh spawn waits on :meth:`PendingWorkerHandle.await_identity` for its session id
#: (``[harness] identity_timeout_seconds``). Declared beside the seam it bounds so the selftest, which reads no runner
#: settings, waits the declared default rather than a copy of it.
IDENTITY_TIMEOUT_KEY = ConfigKey("harness.identity_timeout_seconds", NUMBER, default=60.0, lifetime=Lifetime.PASS)


def declared_identity_timeout_seconds() -> float:
    """The default :data:`IDENTITY_TIMEOUT_KEY` declares."""
    default = IDENTITY_TIMEOUT_KEY.default
    if not isinstance(default, int | float):
        raise TypeError(f"{IDENTITY_TIMEOUT_KEY.path} declares a non-numeric default: {default!r}")
    return float(default)


class HarnessSpawnError(RuntimeError):
    """The harness binary could not be launched (missing binary, bad workdir); ``spawn`` raises it."""


class HarnessVersionChangedError(HarnessSpawnError):
    """The harness now reports another version than the runner last advertised for it; the launch is refused before
    anything starts, and the advertised version is to be observed afresh."""


class WorkerIdentityError(RuntimeError):
    """``PendingWorkerHandle.await_identity`` could not confirm the launch's session id.
    Distinct from :class:`HarnessSpawnError`: a real process already exists, so the
    caller must kill its group, never treat it as "nothing started"."""


@domain_model
@dataclass(frozen=True)
class WorkerPreamble:
    """The runner's machine-local preamble prepended to the envelope: held
    environments, lease identity and token, the local-API URL, the spawn cwd, and
    injected capture paths. Never sent to the hub."""

    environments: list[AcquiredEnvironment]
    lease_id: str
    local_api_url: str
    workspace_root: str = ""  # the spawn cwd; empty falls back to the first env's workdir
    prompt_prefix: str = ""  # prepended to the envelope prompt; empty prepends nothing
    stdout_path: str = ""  # per-lease stdout capture, outliving the process; empty discards
    stderr_path: str = ""  # per-lease stderr capture; empty discards
    lease_token: str = ""  # a per-spawn identity var, never a daemon secret
    tmpdir: str = ""  # per-lease scratch directory (BLIZZARD_TMPDIR); empty disables it
    worker_programs: bool = False  # point the worker's traces exporter, and winter's, at the runner's receiver
    traceparent: str = ""  # the step root's W3C traceparent; empty (tracing off) sets no trace variable


@domain_model
@dataclass(frozen=True)
class WorkerHandle:
    """The facts a launch is authoritative on once identified — this IS a
    :class:`PendingWorkerHandle` for any harness that already knows its session id at
    launch (every binding today): ``await_identity`` is trivially itself. A harness
    whose identity only arrives later returns a distinct pending type instead."""

    session_id: str  # harness-assigned where it self-assigns, else the honored hint
    pid: int
    process_start_time: str  # stable across pid reuse — REAP keys on (pid, start_time)
    pgid: int  # the owned process group — every launch gets one; never absent in memory
    confirm_durable: Callable[[], None] = field(
        default=lambda: None, compare=False
    )  # disarms the daemon-death kill signal once durably recorded; no-op default

    def await_identity(self, timeout: float) -> WorkerHandle:
        """Already identified at launch — this handle is its own phase two."""
        return self


@domain_model
@dataclass(frozen=True)
class ResumeHandle:
    """The OS facts a resume launch is authoritative on: its pid and the REAL
    process group the launcher recorded for it — never inferred as ``pid`` at the call
    site. Mirrors :class:`WorkerHandle`'s shape exactly: a resume launches deferred
    just like a fresh spawn or a judge, so it carries the same disarm signal and start time."""

    pid: int
    pgid: int
    process_start_time: str  # stable across pid reuse — `_wake` records it straight through
    confirm_durable: Callable[[], None] = field(
        default=lambda: None, compare=False
    )  # disarms the daemon-death kill signal once durably recorded; no-op default


class PendingWorkerHandle(Protocol):
    """``spawn``'s own phase-one return: the launched process's OS facts — pid, start
    time, and owned group — durable-worthy before any identity is known. A Protocol, not a
    dataclass, since ``await_identity`` may block or read a stream rather than merely
    return data already in hand."""

    @property
    def pid(self) -> int: ...

    @property
    def process_start_time(self) -> str: ...

    @property
    def pgid(self) -> int: ...

    def await_identity(self, timeout: float) -> WorkerHandle:
        """Block up to ``timeout`` seconds for this launch's authoritative session id.

        Raises :class:`WorkerIdentityError` on a timeout, a malformed reply, or the
        process exiting before identity arrived — never returns an empty session id."""
        ...

    def confirm_durable(self) -> None:
        """Call once — and only once the caller's own durable record
        naming this launch's pid/pgid has actually landed. Before that, the daemon's own
        death (crash or graceful, indistinguishable to the OS) must still kill this launch
        outright (the execution spec's narrow handshake window); after, neither should, so
        the recorded generation can be re-adopted rather than orphaned. Idempotent."""
        ...


class IHarnessWorkerLifecycle(Protocol):
    """Spawning, resuming, and judging a worker process (``bzh:seam-size-ceiling``). Every
    ``session_cwd`` is the session's spawn cwd, whatever it resolved to: a harness
    scoping sessions to their launch directory never completes a turn run from anywhere else."""

    def launch_settings(
        self,
        model: str | None = None,
        effort: str | None = None,
        compaction_window: str | None = None,
        *,
        prompt_prefix: str = "",
    ) -> SessionSettings:
        """Capture the launch values for one invocation."""
        ...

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
        """Start a headless worker; return its pending handle — pid, start time, and
        process group, before identity is confirmed. ``model``/``effort``/
        ``compaction_window`` arrive already resolved. Each
        binding applies the knobs its harness needs per invocation; ``resume_from`` (#115)
        continues a session. ``await_identity``'s result is authoritative."""
        ...

    def honors_session_hint(self) -> bool:
        """True iff a fresh spawn's identified session id always equals ``session_hint``.
        A harness that preassigns the id declares ``True``; a self-assigning one declares
        ``False``."""
        ...

    def observe_version(self) -> str | None:
        """The configured harness binding's version, observed right now, or ``None`` when
        it could not be — bounded and non-raising (never a property: this may run a
        subprocess). Uncached, so a self-updated binary is reflected on the next call."""
        ...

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
        """Headless resume-with-message; returns the new launch's pid and its REAL,
        launcher-recorded process group, never a caller-inferred ``pgid=pid``. Kill
        first. ``stdout_path`` is the injected stdout capture; empty inherits stdout.
        ``preamble``/``chunk_id`` re-supply the per-lease identity ``--resume`` inherits
        none of. The caller supplies the session's resolved ``model``/``effort``/
        ``compaction_window``; the binding applies its supported resume parameters."""
        ...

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
        """Launch the judgement prompt into the session and return immediately — the
        detached half of the launch/collect elicitation.

        Mirrors ``spawn``: the reply lands in ``output_path`` (never empty — an unwritable
        target raises ``HarnessSpawnError`` rather than proceeding uncollectable) and the
        caller reads it back once the returned handle's process has exited. ``model``
        supplies the session stamp to bindings that reassert it. ``preamble``/``chunk_id``
        re-supply worker identity. Supported bindings reassert ``compaction_window`` and
        ``effort`` as needed."""
        ...

    def resume_command(
        self,
        session_cwd: str,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        attended: bool = False,
    ) -> str:
        """The literal interactive-takeover shell command for the escalation record.

        ``attended=True`` composes the exec'd command (#258), reasserting the harness's configured permission
        posture; the default composes the advertised paste string. Carries the stamped ``model``/``effort``,
        deliberately no ``compaction_window`` (not a fleet-driven turn)."""
        ...

    def identity_env(self, preamble: WorkerPreamble, chunk_id: str, session_id: str) -> dict[str, str]:
        """The per-lease worker-identity child env spawn/judge/resume are built from.

        Exposed on the seam because ``--resume`` inherits no spawn env. It
        is never rendered into the printable ``resume_command``: the lease token stays
        off display surfaces."""
        ...

    def orphan(self, session_id: str) -> None:
        """Stop the turn of a worker the runner just killed, or that exited without a result, when it can outlive
        its worker. Best effort and bounded: a failure is logged, never raised. The runner chooses ``session_id`` and
        never hands over a session under takeover; a binding whose worker owns its turn's processes does nothing."""
        ...

    def reconcile(self, session_ids: Sequence[str]) -> int:
        """Stop any turn still running in ``session_ids`` as the daemon starts, before any restart resume, and return
        how many it stopped: each is a session whose generation the runner's own records hold unfinished, with no live
        worker and no takeover. Best effort and bounded, like :meth:`orphan`; the runner chooses every id, and a binding
        whose worker owns its turn's processes does nothing and stops none."""
        ...


class IHarnessModelResolution(Protocol):
    """Resolving an authored model/effort/compaction-window preference to this harness's
    own vocabulary (``bzh:seam-size-ceiling``) — never failing a spawn over an
    unresolvable one."""

    def resolve_model(self, preferences: Sequence[str]) -> str:
        """Resolve a preference list to a native model name: left-to-right,
        first resolvable entry wins; an unresolvable entry is skipped, never an error; an
        empty or fully-unresolvable list falls back to the adapter default. Tier aliases
        are unordered roles, never a scale — nothing substitutes downward (pinned by
        ``tests/unit/runner/harness/claude_code/test_pin.py``). Expressed in terms of :meth:`resolve_model_strict`."""
        ...

    def resolve_model_strict(self, preferences: Sequence[str]) -> str | None:
        """:meth:`resolve_model`'s own strict half: the same left-to-right walk, but ``None``
        rather than the adapter default when nothing in ``preferences`` resolves — the
        "nothing authored resolved" a multi-harness selection reads, which
        :meth:`resolve_model`'s always-a-model contract cannot itself express."""
        ...

    def resolve_effort(self, value: str | None) -> str | None:
        """Resolve an authored effort value to this harness's native tier.

        A single value rather than a list: every adapter can map an ordinal *somewhere*.
        ``low|medium|high|max`` is the well-known vocabulary. ``None`` in returns ``None``,
        as does a harness with no effort knob at all, which never fails a spawn over one."""
        ...

    def resolve_compaction_window(self, value: str | None) -> str | None:
        """Resolve an authored compaction-window value to this harness's own vocabulary —
        the same never-fails-a-spawn contract as ``resolve_effort``:
        unrecognized, unsupported, and ``None`` all return ``None``."""
        ...

    def resolvable_tier_ids(self) -> tuple[str, ...]:
        """The tier ids this adapter can resolve — built-ins and any
        operator-declared alias alike, an overridden id appearing once. The capability
        snapshot's own source; never itself a spawn-time resolution."""
        ...

    def supported_models(self) -> tuple[str, ...]:
        """The native model names or glob patterns this adapter accepts — the declared list, else the harness's
        built-in vocabulary. The one list that gates native-name resolution and is reported to the hub."""
        ...


class IHarnessVerdictParsing(Protocol):
    """Parsing a worker's raw output into a verdict, a usability check, and its free-text
    assessment (``bzh:seam-size-ceiling``)."""

    def parse_verdict(self, output: str) -> str | None:
        """Parse the ``<Choice>{name}</Choice>`` reply into a choice name, else ``None``."""
        ...

    def has_usable_output(self, output: str) -> bool:
        """True when ``output`` carries a well-formed result envelope — independent of
        whether it names a verdict, which a legitimate ask-instead-of-a-choice reply also
        lacks. A process killed mid-write (an OOM, a ``kill -9``) can leave a non-empty but
        truncated/malformed ``output``, which this reports as unusable — indistinguishable
        from no output at all."""
        ...

    def parse_assessment(self, output: str) -> str:
        """Parse the judgement reply's free-text assessment — the payload after the Choice.

        The verdict reply is ``<Choice>{name}</Choice>`` plus the worker's prose
        assessment of the node's checks. Empty string when the reply carries no
        assessment."""
        ...


class IHarnessUsageAccounting(Protocol):
    """Turning a worker's raw output or transcript into a usage sample
    (``bzh:seam-size-ceiling``) — the result-envelope path and the envelope-less
    transcript-sum fallback."""

    def needs_usage_transcript(self, output: str, *, model: str | None = None) -> bool:
        """Whether this invocation needs transcript evidence to price against the right model.

        True either because the envelope itself omits one (Claude Code, independent of
        ``model``) or because ``model`` is unresolved and this binding has no configured
        default of its own to fall back on (OpenCode) — never true merely because ``model``
        is unresolved: a binding with its own default prices off that without paying for
        a read."""
        ...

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
        """Translate a result envelope's ``usage`` + its cost figure into a sample.

        ``kind`` names which invocation produced ``output`` — never inferred; ``model`` is the expected session
        model for comparison or a fallback where the binding supports it. ``transcript_lines`` are this
        invocation's own assistant records for bindings whose envelope omits the observed model. ``None``
        when no envelope. ``invocation_start`` and ``invocation_end`` bound descendant
        work in a session shared across invocations.
        Cost rides verbatim, its scope on ``cost_scope_tokens`` — unresolved, and never
        folded into the sample's separate ``estimated_cost_usd``."""
        ...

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
        """Sum per-message ``usage`` across a session transcript's raw JSONL lines.

        The envelope-less fallback for a worker killed before its result envelope: token counts
        and ``cost_usd=None`` (a transcript carries no billed figure), maybe an estimate.
        ``model`` is the expected session model for comparison or a binding-specific fallback.
        ``observed`` is what :meth:`observed_model` already returned for these same ``lines``,
        when the caller made that observation — used as-is, never re-derived; ``None`` makes the
        adapter derive it from ``lines`` itself. The sample's model is the observed one, never
        ``model`` in its place: an alias the lease requested never stands in for the model that ran."""
        ...

    def observed_model(self, lines: Sequence[str]) -> str | None:
        """The model a transcript range names as having actually run, or ``None`` when it names
        none — never a fallback literal, so "observed nothing" reads apart from "observed the
        default"."""
        ...

    def launched_effort(self, model: str | None, effort: str | None) -> str | None:
        """The effort this binding sends for a lease's stamped ``model`` and ``effort``, in its
        own name — ``None`` when its launch sends none, so a usage sample never names an effort
        that did not run."""
        ...


class IHarnessUsageLimits(Protocol):
    """Classifying an invocation's own output as a subscription-usage-limit exit
    (``bzh:seam-size-ceiling``) — a slice of its own rather than joining
    ``IHarnessUsageAccounting``: that slice's mandate is producing a ``UsageSample``, this
    one a fact the loop decides what to do with (``bzh:deterministic-shell``)."""

    def classify_usage_limit(self, output: str, lines: Sequence[str], now: datetime) -> UsageLimit | None:
        """``None`` when this invocation was not usage-limited. ``output`` is the
        invocation's own captured stdout; ``lines`` is its transcript range (generation
        boundary to judge boundary or tail) — which one carries the harness's own signal
        is this adapter's to know. Never raises: an unparseable reset time returns a
        ``UsageLimit`` with ``resets_at=None``, not a guess."""
        ...


class IHarnessProviderOverload(Protocol):
    """Classifying an invocation's own exit as a provider-overloaded (529) one
    (``bzh:seam-size-ceiling``) — its own slice for the same reason
    ``IHarnessUsageLimits`` is: a fact the loop decides what to do with
    (``bzh:deterministic-shell``), not a ``UsageSample``."""

    def classify_provider_overload(self, output: str, lines: Sequence[str]) -> ProviderOverload | None:
        """``None`` when this invocation did not exit on a provider overload. ``output`` is
        the invocation's own captured stdout; ``lines`` is its transcript range (generation
        boundary to judge boundary or tail) — which one carries the harness's own signal is
        this adapter's to know. Never raises."""
        ...


class IHarnessHealthProbe(Protocol):
    """The evidence a harness-health evaluation needs that no other adapter seam supplies —
    binary discovery, provider authentication, the binding's supported-version declaration,
    and its declared degradations."""

    def binary_present(self) -> bool:
        """Whether the configured binary resolves right now — bounded and non-raising,
        the standalone half of :meth:`IHarnessWorkerLifecycle.observe_version`'s own
        presence check, for a caller that needs presence without paying for a version probe."""
        ...

    def probe_authentication(self) -> bool:
        """Whether this binding's provider credentials are present and usable, observed
        right now — bounded and non-raising, never a network round trip that could delay
        a health check indefinitely."""
        ...

    def config_conflicts(self) -> tuple[str, ...]:
        """Ambient settings this binding's worker would load that defeat the runner's required
        wiring, each rendered as its file and key (never content); empty when none or when the
        binding has no such check. Bounded and non-raising."""
        ...

    def supported_version(self) -> SpecifierSet | None:
        """This binding's declared admitted-version range as a semver ``SpecifierSet``, or
        ``None`` when it declares no range at all. Checked through
        :func:`~winter_fleet.runner.harness.admission.version_admitted`, never
        equality against one literal; ``None`` is the only "no constraint" value — an
        *empty* ``SpecifierSet`` would instead admit every version."""
        ...

    def supported_version_display(self) -> str | None:
        """:meth:`supported_version`'s own declared literal display string, or ``None``
        alongside its ``None`` — never ``str(SpecifierSet)``, whose clause order does not
        match how the range reads in docs."""
        ...

    def normalize_version(self, raw: str | None) -> str | None:
        """This binding's own raw ``observe_version`` output, reduced to the bare version
        :meth:`supported_version`'s membership check and any corpus lookup compare against —
        each binding owns its own raw shape, never a normalizer shared across bindings by
        default."""
        ...

    def classifies_offline(self) -> bool:
        """Whether this binding backs its admitted range with a committed offline
        compatibility corpus at all — declared here rather than read from the filesystem
        (``bzh:pluggable-seams``), so a corpus going missing degrades that one binding's own
        health rather than silently downgrading it to membership-only admission. ``False``
        means an admitted version is never run through ``classify_offline`` at all."""
        ...

    def declared_degradations(self) -> tuple[DeclaredDegradation, ...]:
        """Every known, non-blocking compatibility gap this binding declares about
        itself — reported diagnostics only, never a spawn-time decision."""
        ...


class EverySpawnRootProbe:
    """One binding's health probe over every spawn root its workers start in: each of ``probes`` was built for one
    root, so ambient conflicts are the union of theirs, and every other answer — the same for every root — is the
    first's."""

    def __init__(self, probes: Sequence[IHarnessHealthProbe]) -> None:
        self._probes = tuple(probes)
        self._first = self._probes[0]

    def binary_present(self) -> bool:
        return self._first.binary_present()

    def probe_authentication(self) -> bool:
        return self._first.probe_authentication()

    def config_conflicts(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(conflict for probe in self._probes for conflict in probe.config_conflicts()))

    def supported_version(self) -> SpecifierSet | None:
        return self._first.supported_version()

    def supported_version_display(self) -> str | None:
        return self._first.supported_version_display()

    def normalize_version(self, raw: str | None) -> str | None:
        return self._first.normalize_version(raw)

    def classifies_offline(self) -> bool:
        return self._first.classifies_offline()

    def declared_degradations(self) -> tuple[DeclaredDegradation, ...]:
        return self._first.declared_degradations()


_every_spawn_root_probe_conforms: type[IHarnessHealthProbe] = EverySpawnRootProbe


class IHarnessLifecycleAndVerdict(IHarnessWorkerLifecycle, IHarnessVerdictParsing, Protocol):
    """Worker lifecycle plus verdict parsing, combined into the one slice a consumer
    needing both takes rather than the full adapter (``bzh:seam-size-ceiling``)."""


class IHarnessSelfTestSeam(IHarnessWorkerLifecycle, IHarnessVerdictParsing, IHarnessUsageAccounting, Protocol):
    """Worker lifecycle, verdict parsing, and usage accounting plus ``transcript_source``
    (``bzh:seam-size-ceiling``) — no model-resolution slice."""

    def transcript_source(self) -> IHarnessTranscriptSource: ...


class IHarnessAdapter(
    IHarnessWorkerLifecycle,
    IHarnessModelResolution,
    IHarnessVerdictParsing,
    IHarnessUsageAccounting,
    IHarnessUsageLimits,
    IHarnessProviderOverload,
    Protocol,
):
    """The coding-harness seam: its six narrower slices (``bzh:seam-size-ceiling``) plus
    ``transcript_source``. Dumb: translates, never decides."""

    def transcript_source(self) -> IHarnessTranscriptSource:
        """This harness's transcript source.

        An accessor rather than three methods folded onto this Protocol: the source is a
        cohesive sub-seam with its own configuration and lifetime. A harness with no
        on-disk transcript binds a null source, so no caller needs a null check."""
        ...
