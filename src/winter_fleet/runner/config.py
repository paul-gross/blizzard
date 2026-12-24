"""Runner runtime configuration — resolved from a runtime directory.

The store URL is the single portability knob (``bzh:sql-portable``), defaulting to embedded sqlite."""

from __future__ import annotations

import base64
import binascii
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.flags import FlagRegistry, FlagResolution, HeldKey
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.setting_names import (
    HUB_URL,
    RUNNER_ENV_PASSTHROUGH,
    RUNNER_GATES,
    RUNNER_HOST,
    RUNNER_PORT,
    RUNNER_PROMPT,
    RUNNER_PUBLIC_URL,
    RUNNER_SESSION_SECRET,
    RUNNER_SETTINGS,
    RUNNER_TRANSCRIPTS_ROOT,
    SettingConflict,
    named_secret,
    resolved,
)
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.runner.auth.roles import RolePolicy
from winter_fleet.runner.auth.session import CALLBACK_PATH
from winter_fleet.runner.config_table import ConfigError, Table
from winter_fleet.runner.environments.factory import WorkspaceSettings
from winter_fleet.runner.environments.provider import WorkspaceRepo
from winter_fleet.runner.environments.workspaces import home_workspace_id
from winter_fleet.runner.harness.adapter import declared_identity_timeout_seconds
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.bundle import HARNESS_CONFIG_DIRNAME
from winter_fleet.runner.harness.harness_shared import WINTER_OTEL_PREFIX
from winter_fleet.runner.harness.wiring import HarnessSections, HarnessSettings, is_model_override, worker_env_refusal
from winter_fleet.runner.harness.workspace_prompts import PACKAGED, UnknownWorkspacePromptSample
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.leases.activity import DEFAULT_HUNG_AFTER_SECONDS, DEFAULT_NO_PROGRESS_AFTER_SECONDS
from winter_fleet.runner.leases.overload import (
    DEFAULT_OVERLOAD_ATTEMPTS,
    DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS,
    DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS,
)
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.lifecycle.retention import (
    DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS,
    DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS,
    DEFAULT_HEARTBEAT_RETENTION_DAYS,
    DEFAULT_OUTBOUND_RETENTION_DAYS,
    DEFAULT_USAGE_SAMPLE_RETENTION_DAYS,
)
from winter_fleet.runner.lifecycle.shutdown_drain import DEFAULT_SHUTDOWN_DRAIN_SECONDS
from winter_fleet.runner.process.child_env import DEFAULT_WORKER_SHELL, AllowlistedEnv, ChildEnv
from winter_fleet.runner.public_origins import PublicOrigins
from winter_fleet.runner.route_paths import runner_prefix
from winter_fleet.runner.throttle.settings import (
    DAY_NAMES,
    DEFAULT_ASSUMED_RESET_SECONDS,
    DEFAULT_BUDGET_WINDOW_HOURS,
    DEFAULT_PACE_LEAD_PCT,
    DEFAULT_UNCONFIRMED_GRACE_SECONDS,
    BudgetSettings,
    HoldOrRelease,
    PaceSettings,
    ScheduleSettings,
    Span,
    TaperStep,
    ThrottleSettings,
    UtilizationSettings,
)
from winter_fleet.runner.tracing.config import RunnerTracingConfig

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8431

ENV_HOST = RUNNER_HOST.name
ENV_PORT = RUNNER_PORT.name
ENV_HUB_URL = HUB_URL.name
ENV_GATES = RUNNER_GATES.name  # comma-separated node names this runner gates
#: What a freshly scaffolded runner serves: the project every tenant holds from its creation.
SCAFFOLD_PROJECTS: tuple[str, ...] = ("default",)
#: The agents a scaffolded runner runs at once.
SCAFFOLD_AGENTS = 1
ENV_RUNNER_PROMPT = RUNNER_PROMPT.name  # the built-in preamble's override, inline
# Where the harness writes session transcripts; empty resolves to a default at
# the composition root, never here.
ENV_TRANSCRIPTS_ROOT = RUNNER_TRANSCRIPTS_ROOT.name
ENV_ENV_PASSTHROUGH = RUNNER_ENV_PASSTHROUGH.name  # comma-separated names seeded into [worker] env_passthrough
# The browser-reachable base URLs this runner answers on, comma-separated.
ENV_PUBLIC_URL = RUNNER_PUBLIC_URL.name

# Reconciliation-loop defaults.
DEFAULT_HUB_URL = "http://127.0.0.1:8421"  # the hub's default bind (band +2)
DEFAULT_RUNNER_NAME = "runner-local"
DEFAULT_BASE_BRANCH = "main"
# The env var NAMING the secret that signs this runner's session cookie, likewise name-only in the toml.
DEFAULT_SESSION_SECRET_ENV = RUNNER_SESSION_SECRET.name
# HMAC-SHA256's block-safe floor: a decoded secret shorter than this is refused at load.
MIN_SESSION_SECRET_BYTES = 32
DEFAULT_ENV_POOL: tuple[str, ...] = ("e1",)
DEFAULT_MAX_ENVIRONMENTS = 10
# The runner-ceiling rolling window's default length — a ceiling with no
# declared window still needs one to sum over.
DEFAULT_RUNNER_CEILING_WINDOW_HOURS = 24.0
# How often the tick re-samples the harness's rate-limit windows — a
# diagnostic, best-effort read, not a spend control.
DEFAULT_EXTERNAL_USAGE_SAMPLE_INTERVAL_SECONDS = 300
# A year: far past any provider's window, and short of the durations a reset cannot be added to.
_MAX_HOLD_SECONDS = 366 * 24 * 60 * 60
# Structural-only: `[[subscription]]` required keys — `provider` is
# unvalidated, since an undeclared sampler binding is simply unsampled, not a load failure.
_REQUIRED_SUBSCRIPTION_KEYS = ("slug", "name", "provider")
# Well under the minutes a context takes to move; each read is a bounded tail read.
DEFAULT_CONTEXT_SAMPLE_INTERVAL_SECONDS = 60
#: How long a judgement elicitation may go, from its first launch, before it is relaunched or given up.
DEFAULT_VERDICT_STALE_AFTER_SECONDS = 900
#: How many trailing characters of a check's combined output the judge sees as evidence.
DEFAULT_CHECK_OUTPUT_CHARS = 4000
DEFAULT_AUTH_HUB_ROLE = "mirror"
#: How long a runner-page sign-in lasts: hours, not days — renewal is a silent bounce through the hub, so a short
#: session costs nothing but an invisible round trip.
DEFAULT_AUTH_SESSION_SECONDS = 28800
# How long a worker's captured stdout/stderr survive after release before the periodic
# sweep prunes them — long enough to investigate a stalled or rate-limited
# invocation days after the fact.
DEFAULT_WORKER_STDOUT_RETENTION_DAYS = 14
#: Seconds a timed host waits from the end of one tick to the start of the next.
DEFAULT_TICK_SECONDS = 30.0
#: The timeout on each of a runner loop's calls to the hub.
DEFAULT_HUB_TIMEOUT_SECONDS = 30.0
DEFAULT_WINTER_TIMEOUT_SECONDS = 120.0
# Both switches are off until an operator turns them on.
DEFAULT_QUEUE_STRICT = False
DEFAULT_TRANSCRIPTS_SHIP = False


def scaffold_environ() -> dict[str, str]:
    """The environment a scaffold seeds from, each runner setting under its Winter name whichever name supplied it;
    :class:`ConfigError` when a setting's two names disagree."""
    try:
        return resolved(RUNNER_SETTINGS.pairs, os.environ)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc


def resolve_session_secret(env_name: str) -> bytes:
    """The session-signing secret held (base64) in the env var *env_name*; ``b""`` when unset or
    empty. A value that is not base64 or decodes under :data:`MIN_SESSION_SECRET_BYTES` raises a
    :class:`ConfigError` naming the variable and never the value."""
    try:
        raw = (named_secret(env_name) or "").strip()
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc
    if not raw:
        return b""
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError(f"{env_name} must be base64 (e.g. `openssl rand -base64 48`)") from None
    if len(decoded) < MIN_SESSION_SECRET_BYTES:
        raise ConfigError(f"{env_name} must decode to at least {MIN_SESSION_SECRET_BYTES} bytes")
    return decoded


def effective_autonomy_source(sections: HarnessSections, shared_key_set: bool) -> str:
    """Where the effective autonomy posture comes from: the first binding's legacy override key,
    else `[harness] autonomy` when the key is set, else `"default"`."""
    overrides = [override for s in sections if (override := s.autonomy_override()) is not None]
    if overrides:
        return overrides[0]
    return "[harness] autonomy" if shared_key_set else "default"


def parse_autonomy(value: object, path: Path) -> Autonomy:
    """The ``[harness] autonomy`` value; absent resolves to :attr:`Autonomy.Dangerous`."""
    if value is None:
        return Autonomy.Dangerous
    try:
        return Autonomy(value)
    except ValueError:
        allowed = ", ".join(repr(a.value) for a in Autonomy)
        raise ConfigError(f"[harness] autonomy must be one of {allowed}, got {value!r} (in {path})") from None


def parse_harness_config_dir(value: object, root: Path, path: Path) -> Path | None:
    """The ``[harness] config_dir`` operator bundle: ``~`` expands, the path must be absolute,
    and it may not be the runner's own ``harness-config`` root or inside it."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[harness] config_dir must be a non-empty path string, got {value!r} (in {path})")
    expanded = Path(value).expanduser()
    if not expanded.is_absolute():
        raise ConfigError(f"[harness] config_dir must be absolute (~ allowed), got {value!r} (in {path})")
    effective = (root / HARNESS_CONFIG_DIRNAME).resolve()
    if expanded.resolve().is_relative_to(effective):
        raise ConfigError(
            f"[harness] config_dir {value!r} is the runner's own {effective} or inside it; "
            f"name a directory the operator owns (in {path})"
        )
    return expanded


def workspace_repos(workspace: ConfigView) -> tuple[WorkspaceRepo, ...]:
    raw = as_list(workspace.get("repo", []))
    if raw is None:
        raise ConfigError("[[workspace_repo]] must be an array of tables")
    repos: list[WorkspaceRepo] = []
    for entry in raw:
        table = as_table(entry)
        if table is None or not isinstance(table.get("name"), str) or not isinstance(table.get("url"), str):
            raise ConfigError("[[workspace_repo]] requires name and url strings")
        view = workspace.element("repo", entry)
        name, url = view.get("name"), view.get("url")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) or not url.strip():
            raise ConfigError(f"invalid [[workspace_repo]] name or url: {entry!r}")
        if any(repo.name == name for repo in repos):
            raise ConfigError(f"duplicate [[workspace_repo]] name {name!r}")
        repos.append(WorkspaceRepo(name, url))
    return tuple(repos)


def expanded_path_prepend(raw: tuple[str, ...]) -> tuple[str, ...]:
    """Expand ``~`` in each ``[worker] path_prepend`` entry and store it absolute; a
    still-relative entry after expansion raises, naming the offending key."""
    expanded: list[str] = []
    for entry in raw:
        path = Path(entry).expanduser()
        if not path.is_absolute():
            raise ConfigError(f"[worker] path_prepend entries must be absolute (~ allowed), got {entry!r}")
        expanded.append(str(path))
    return tuple(expanded)


def parsed_worker_shell(raw: object) -> str:
    """The ``[worker] shell``: unset is the default bash; otherwise a non-empty absolute path (``~`` allowed)."""
    if raw is None:
        return DEFAULT_WORKER_SHELL
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"[worker] shell must be a non-empty path string, got {raw!r}")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ConfigError(f"[worker] shell must be absolute (~ allowed), got {raw!r}")
    return str(path)


def worker_shell_refusal(shell: str) -> str | None:
    """Why ``shell`` cannot run a worker's Bash tool — absent or not executable — or ``None`` when it can."""
    path = Path(shell)
    if not path.is_file():
        return f"[worker] shell {shell} does not exist or is not a file"
    if not os.access(path, os.X_OK):
        return f"[worker] shell {shell} is not executable"
    return None


@domain_model
@dataclass(frozen=True)
class Spend:
    """The ``[cost]`` table's spend controls (epic #57) — absent means uncapped."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Spend:
        return cls(Table.of(view))

    @property
    def chunk_cap_usd(self) -> float | None:
        return self.table.real("chunk_cap_usd")

    @property
    def ceiling_usd(self) -> float | None:
        return self.table.real("runner_ceiling_usd")

    @property
    def window_hours(self) -> float:  # ast-grep-ignore: bzh:property-delegates
        """Defaulted whether or not a ceiling is set alongside it."""
        hours = self.table.real("window_hours")
        return DEFAULT_RUNNER_CEILING_WINDOW_HOURS if hours is None else hours


_SPAN = re.compile(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})")


def _percent(view: ConfigView, key: str, *, path: str, above_zero: bool = False) -> float | None:
    """The number at ``key`` within 0 to 100 (0 exclusive when ``above_zero``), or ``None`` when absent; each refusal
    names ``path``, the key's full path."""
    if key not in view:
        return None
    value = view.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{path} must be a number, got {value!r}")
    if not (0 < value <= 100 if above_zero else 0 <= value <= 100):
        bound = "above 0 and at most 100" if above_zero else "between 0 and 100"
        raise ConfigError(f"{path} must be {bound}, got {value!r}")
    return float(value)


def _signed_percent(view: ConfigView, key: str, *, path: str) -> float | None:
    if key not in view:
        return None
    value = view.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{path} must be a number, got {value!r}")
    if not -100 <= value <= 100:
        raise ConfigError(f"{path} must be between -100 and 100, got {value!r}")
    return float(value)


def _positive(view: ConfigView, key: str, *, path: str) -> float | None:
    """The number at ``key`` above zero, or ``None`` when absent."""
    if key not in view:
        return None
    value = view.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"{path} must be a positive number, got {value!r}")
    return float(value)


def _labels(view: ConfigView, key: str, *, path: str) -> tuple[str, ...] | None:
    """The non-empty list of non-blank strings at ``key``, or ``None`` when absent."""
    if key not in view:
        return None
    value = view.get(key)
    items = as_list(value)
    if items is None or not items:
        raise ConfigError(f"{path} must be a non-empty list of strings, got {value!r}")
    labels: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{path} must be a non-empty list of strings, got {value!r}")
        labels.append(item.strip())
    return tuple(labels)


def _minute_of_day(hours: str, minutes: str, *, path: str, span: str) -> int:
    if int(hours) > 23 or int(minutes) > 59:
        raise ConfigError(f"{path} span {span!r} is not a 24-hour time")
    return int(hours) * 60 + int(minutes)


def _span(text: object, *, path: str) -> Span:
    match = _SPAN.fullmatch(text.strip()) if isinstance(text, str) else None
    if match is None or not isinstance(text, str):
        raise ConfigError(f"{path} span {text!r} must be HH:MM-HH:MM")
    start = _minute_of_day(match[1], match[2], path=path, span=text)
    end = _minute_of_day(match[3], match[4], path=path, span=text)
    if start == end:
        raise ConfigError(f"{path} span {text!r} has zero length")
    return Span(start, end)


@domain_model
@dataclass(frozen=True)
class Throttle:
    """The ``[runner.throttle]`` table — the throttles a runner's gate asks. Absent, or a table naming no lever,
    means only the subscription floor holds the runner back."""

    view: ConfigView

    @classmethod
    def of(cls, view: ConfigView | None) -> Throttle:
        return cls(ConfigView.blank() if view is None else view)

    def settings(self, *, ceiling_usd: float | None, ceiling_window_hours: float) -> ThrottleSettings | None:
        """The configured levers and hold-or-release choices, parsed once; each refusal is a :class:`ConfigError`
        naming its key. The runner's ``ceiling_usd`` over ``ceiling_window_hours`` is what a budget must stay below.
        ``None`` when the table configures none of them."""
        pace, utilization, schedule = self._pace(), self._utilization(), self._schedule()
        budget = self._budget(ceiling_usd, ceiling_window_hours)
        on_decline, on_usage_limit = self._hold_or_release("on_decline"), self._hold_or_release("on_usage_limit")
        if (pace, utilization, budget, schedule) == (None, None, None, None) and HoldOrRelease.RELEASE not in (
            on_decline,
            on_usage_limit,
        ):
            return None
        return ThrottleSettings(
            pace, utilization, budget, schedule, on_decline=on_decline, on_usage_limit=on_usage_limit
        )

    def _hold_or_release(self, key: str) -> HoldOrRelease:
        if key not in self.view:
            return HoldOrRelease.HOLD
        raw = self.view.get(key)
        try:
            return HoldOrRelease(raw)
        except ValueError:
            choices = " or ".join(repr(choice.value) for choice in HoldOrRelease)
            raise ConfigError(f"throttle.{key} must be {choices}, got {raw!r}") from None

    def _pace(self) -> PaceSettings | None:
        if "pace" not in self.view:
            return None
        table = self.view.table("pace")
        window = None
        if "window" in table:
            window = table.get("window")
            if not isinstance(window, str) or not window.strip():
                raise ConfigError(f"throttle.pace.window must be a non-blank string, got {window!r}")
            window = window.strip()
        lead = _signed_percent(table, "lead_pct", path="throttle.pace.lead_pct")
        steps: list[TaperStep] = []
        declared_taper = table.get("taper", [])
        raw = as_list(declared_taper)
        if raw is None:
            raise ConfigError(f"throttle.pace.taper must be an array of tables, got {declared_taper!r}")
        for position, step in enumerate(table.entries("taper"), start=1):
            where = f"throttle.pace.taper[{position}]"
            from_pct = _percent(step, "from_pct", path=f"{where}.from_pct")
            step_lead = _signed_percent(step, "lead_pct", path=f"{where}.lead_pct")
            if from_pct is None or step_lead is None:
                missing = "from_pct" if from_pct is None else "lead_pct"
                raise ConfigError(f"{where}.{missing} is required")
            if steps and from_pct <= steps[-1].from_pct:
                raise ConfigError(f"{where}.from_pct must be above the previous step's {steps[-1].from_pct:g}")
            steps.append(TaperStep(from_pct, step_lead))
        if len(steps) != len(raw):
            raise ConfigError("throttle.pace.taper must be an array of tables")
        return PaceSettings(window, DEFAULT_PACE_LEAD_PCT if lead is None else lead, tuple(steps))

    def _utilization(self) -> UtilizationSettings | None:
        if "utilization" not in self.view:
            return None
        table = self.view.table("utilization")
        below = _percent(table, "below_pct", path="throttle.utilization.below_pct", above_zero=True)
        if below is None:
            raise ConfigError("throttle.utilization.below_pct is required")
        return UtilizationSettings(below, _labels(table, "windows", path="throttle.utilization.windows"))

    def _budget(self, ceiling_usd: float | None, ceiling_window_hours: float) -> BudgetSettings | None:
        if "budget" not in self.view:
            return None
        table = self.view.table("budget")
        usd = _positive(table, "usd", path="throttle.budget.usd")
        if usd is None:
            raise ConfigError("throttle.budget.usd is required")
        hours = _positive(table, "window_hours", path="throttle.budget.window_hours")
        hours = DEFAULT_BUDGET_WINDOW_HOURS if hours is None else hours
        # Both summed over the budget's hours: the ceiling would trip before the budget ever throttled.
        if ceiling_usd is not None and usd >= ceiling_usd * hours / ceiling_window_hours:
            raise ConfigError(
                f"throttle.budget.usd {usd:g} over {hours:g}h must stay below the runner_ceiling_usd {ceiling_usd:g} "
                f"over {ceiling_window_hours:g}h, or the ceiling trips before the budget throttles"
            )
        return BudgetSettings(usd, hours)

    def _schedule(self) -> ScheduleSettings | None:
        if "schedule" not in self.view:
            return None
        table = self.view.table("schedule")
        if "days" not in table and "hours" not in table:
            raise ConfigError("throttle.schedule must name days, hours, or both")
        days = ScheduleSettings().days
        if "days" in table:
            named = _labels(table, "days", path="throttle.schedule.days")
            assert named is not None
            unknown = [name for name in named if name not in DAY_NAMES]
            if unknown:
                raise ConfigError(f"throttle.schedule.days names unknown {unknown[0]!r}; use mon to sun")
            days = tuple(sorted({DAY_NAMES.index(name) for name in named}))
        spans: tuple[Span, ...] = ()
        if "hours" in table:
            listed = _labels(table, "hours", path="throttle.schedule.hours")
            assert listed is not None
            spans = tuple(_span(text, path="throttle.schedule.hours") for text in listed)
        return ScheduleSettings(days, spans)


@domain_model
@dataclass(frozen=True)
class Context:
    """The ``[context]`` table — the live session-context warn lane.

    Config rather than graph content, so the line is re-aimed without re-minting graphs."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Context:
        return cls(Table.of(view))

    @property
    def warn_tokens(self) -> int | None:  # ast-grep-ignore: bzh:property-delegates
        """The line a running session's context is warned about crossing; absent = no lane,
        and nothing is sampled at all."""
        return self.table.count("warn_tokens", 0) or None

    @property
    def sample_interval_seconds(self) -> int:
        return self.table.count("sample_interval_seconds", DEFAULT_CONTEXT_SAMPLE_INTERVAL_SECONDS)


def _usage_api_base(raw: object, slug: str) -> str | None:
    """The validated ``usage_api_base`` of subscription ``slug``: absent is ``None``, otherwise an
    ``http(s)`` URL with a host and no userinfo, query or fragment (the usage path is appended to
    it). A rejection names the slug, never echoing the value, which may
    embed credentials."""
    if raw is None:
        return None
    parsed = urlsplit(raw) if isinstance(raw, str) else None
    if (
        not isinstance(raw, str)
        or parsed is None
        or parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or "@" in parsed.netloc
        or "?" in raw
        or "#" in raw
    ):
        raise ConfigError(
            f"[[subscription]] {slug!r} usage_api_base must be an http(s) URL with a host "
            "and no credentials, query or fragment"
        )
    return raw.rstrip("/")


def _hold_seconds(raw: object, key: str, slug: str) -> int:
    """The floor-hold duration ``key`` of subscription ``slug``: a whole number of seconds from 1 to
    :data:`_MAX_HOLD_SECONDS`, so no reset it is added to leaves the calendar."""
    if not isinstance(raw, int) or isinstance(raw, bool) or not 0 < raw <= _MAX_HOLD_SECONDS:
        raise ConfigError(f"[[subscription]] {slug!r} {key} must be a whole number from 1 to {_MAX_HOLD_SECONDS}")
    return raw


@domain_model
@dataclass(frozen=True)
class SubscriptionDeclaration:
    """One declared provider subscription — the runner-unique, immutable
    join key everything downstream keys on is ``slug``; ``name`` is operator-facing only.

    The host declares them; a runner names the one it spends (:attr:`RunnerConfig.subscriptions`)."""

    slug: str
    name: str
    provider: str
    #: Reuses the legacy field's shape — ``None`` means the sampler
    #: binding's own default.
    credentials_path: str | None = None
    sample_interval_seconds: int = DEFAULT_EXTERNAL_USAGE_SAMPLE_INTERVAL_SECONDS
    #: An HTTP(S) base for the sampler's usage endpoint — ``None`` means the binding's own
    #: provider URL.
    usage_api_base: str | None = None
    #: How long past its expected reset a floor hold waits for a confirming sample before it opens on the clock.
    unconfirmed_grace_seconds: int = DEFAULT_UNCONFIRMED_GRACE_SECONDS
    #: A usage limit naming no reset, with no sample since placing one, expects its reset this long after it was marked.
    assumed_reset_seconds: int = DEFAULT_ASSUMED_RESET_SECONDS

    @classmethod
    def declared(cls, document: ConfigView) -> tuple[SubscriptionDeclaration, ...]:
        """Validate and project the ``[[subscription]]`` entries of ``document``; each rejection names the
        offending entry. An empty list (none authored) is zero declarations; anything else
        non-list (e.g. a singular ``[subscription]`` table) is rejected rather than silently read as zero."""
        declared = document.get("subscription", [])
        raw_declarations = as_list(declared)
        if raw_declarations is None:
            raise ConfigError(
                f"[[subscription]] must be an array of tables, got {type(declared).__name__}: {declared!r}"
            )
        declarations: list[SubscriptionDeclaration] = []
        seen_slugs: set[str] = set()
        for raw_entry in raw_declarations:
            if as_table(raw_entry) is None:
                raise ConfigError(f"[[subscription]] entry must be a table, got {raw_entry!r}")
            entry = document.element("subscription", raw_entry)
            missing = [key for key in _REQUIRED_SUBSCRIPTION_KEYS if key not in entry]
            if missing:
                raise ConfigError(f"[[subscription]] entry is missing required key(s) {missing}: {raw_entry!r}")
            slug = str(entry.get("slug"))
            if not slug:
                raise ConfigError(f"[[subscription]] slug must not be empty: {raw_entry!r}")
            if slug in seen_slugs:
                raise ConfigError(f"duplicate [[subscription]] slug {slug!r}")
            seen_slugs.add(slug)
            credentials_path = str(entry.get("credentials_path")) if entry.get("credentials_path") else None
            usage_api_base = _usage_api_base(entry.get("usage_api_base"), slug)
            declarations.append(
                cls(
                    slug=slug,
                    name=str(entry.get("name")),
                    provider=str(entry.get("provider")),
                    credentials_path=credentials_path,
                    sample_interval_seconds=int(
                        entry.get("sample_interval_seconds", DEFAULT_EXTERNAL_USAGE_SAMPLE_INTERVAL_SECONDS)
                    ),
                    usage_api_base=usage_api_base,
                    unconfirmed_grace_seconds=_hold_seconds(
                        entry.get("unconfirmed_grace_seconds", DEFAULT_UNCONFIRMED_GRACE_SECONDS),
                        "unconfirmed_grace_seconds",
                        slug,
                    ),
                    assumed_reset_seconds=_hold_seconds(
                        entry.get("assumed_reset_seconds", DEFAULT_ASSUMED_RESET_SECONDS), "assumed_reset_seconds", slug
                    ),
                )
            )
        return tuple(declarations)


@domain_model
@dataclass(frozen=True)
class Queue:
    """The ``[queue]`` table — this runner's selection policy over the peeked
    ready queue, applied at :class:`~winter_fleet.runner.lifecycle.claim.ReadyQueue`'s peek seam."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Queue:
        return cls(Table.of(view))

    @property
    def strict(self) -> bool:
        """Off by default: a marked head is reached past for the first unmarked entry.
        ``True`` holds at a marked head instead, yielding no entry rather than falling
        through — that runner's operator has chosen to idle over reaching ahead."""
        return self.table.boolean("strict", DEFAULT_QUEUE_STRICT)


@domain_model
@dataclass(frozen=True)
class WorkerStdout:
    """The ``[worker_stdout]`` table — the periodic sweep's own retention window
    over ``worker-stdout/``, independent of lease release."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> WorkerStdout:
        return cls(Table.of(view))

    @property
    def retention_days(self) -> int:
        return self.table.count("retention_days", DEFAULT_WORKER_STDOUT_RETENTION_DAYS)


@domain_model
@dataclass(frozen=True)
class Workers:
    """The ``[workers]`` table — when a silent worker counts as hung, and when a live one is flagged."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Workers:
        return cls(Table.of(view))

    @property
    def hung_after_seconds(self) -> int:
        """Bounded below ``retention.heartbeat_days`` by the host parse, which reads both tables."""
        return self._seconds("hung_after_seconds", DEFAULT_HUNG_AFTER_SECONDS)

    @property
    def hung_after(self) -> timedelta:
        return timedelta(seconds=self.hung_after_seconds)

    @property
    def no_progress_after_seconds(self) -> int:
        return self._seconds("no_progress_after_seconds", DEFAULT_NO_PROGRESS_AFTER_SECONDS)

    def _seconds(self, key: str, default: int) -> int:
        """A positive TOML integer: ``int()`` would read ``true`` as a one-second cutoff."""
        seconds = self.table.get(key)
        if seconds is None:
            return default
        if type(seconds) is not int or seconds <= 0:
            raise ConfigError(f"workers.{key} must be a positive whole number of seconds, got {seconds!r}")
        return seconds


@domain_model
@dataclass(frozen=True)
class Retention:
    """The ``[retention]`` table — how long the periodic sweep keeps each store's prunable rows. Each window only
    widens or narrows the age cutoff; every store's own keep rules hold regardless."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Retention:
        return cls(Table.of(view))

    @property
    def outbound_days(self) -> int:
        return self._days("outbound_days", DEFAULT_OUTBOUND_RETENTION_DAYS)

    @property
    def heartbeat_days(self) -> int:
        return self._days("heartbeat_days", DEFAULT_HEARTBEAT_RETENTION_DAYS)

    @property
    def execution_observation_days(self) -> int:
        return self._days("execution_observation_days", DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS)

    @property
    def usage_sample_days(self) -> int:
        return self._days("usage_sample_days", DEFAULT_USAGE_SAMPLE_RETENTION_DAYS)

    @property
    def credential_renewal_days(self) -> int:
        return self._days("credential_renewal_days", DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS)

    def windows(self) -> tuple[int, int, int, int, int]:
        """Every window, read once so a load reports any refused one."""
        return (
            self.outbound_days,
            self.heartbeat_days,
            self.execution_observation_days,
            self.usage_sample_days,
            self.credential_renewal_days,
        )

    def _days(self, key: str, default: int) -> int:
        """A positive TOML integer: a zero window would prune a row the instant it is written."""
        days = self.table.get(key)
        if days is None:
            return default
        if type(days) is not int or days <= 0:
            raise ConfigError(f"retention.{key} must be a positive whole number of days, got {days!r}")
        return days


def refuse_heartbeat_retention_within_hung_cutoff(retention: Retention, workers: Workers) -> None:
    """Refuse a heartbeat window that does not outlast the hung cutoff: reap would read a pruned silence as hung."""
    heartbeat_seconds = retention.heartbeat_days * 86400
    if heartbeat_seconds <= workers.hung_after_seconds:
        raise ConfigError(
            f"retention.heartbeat_days ({retention.heartbeat_days} days) must exceed workers.hung_after_seconds "
            f"({workers.hung_after_seconds} seconds)"
        )


@domain_model
@dataclass(frozen=True)
class Transcripts:
    """The ``[transcripts]`` table — the dedicated outbound lane's own switch,
    distinct from the top-level ``transcripts_root`` (the harness source's read location)."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Transcripts:
        return cls(Table.of(view))

    @property
    def ship(self) -> bool:
        """Whether transcript segments are shipped to the hub; off by default."""
        return self.table.boolean("ship", DEFAULT_TRANSCRIPTS_SHIP)

    @property
    def record_max_bytes(self) -> int | None:
        """Override for the pump's own per-record cap; ``None`` keeps its default.
        Must stay at or below the hub's `record_max_bytes` — the ordering
        and its consequence are at :mod:`winter_fleet.runner.transcripts.caps`."""
        return self._cap("record_max_bytes")

    @property
    def chunk_max_bytes(self) -> int | None:
        """Override for the pump's own per-chunk budget; ``None`` keeps its default."""
        return self._cap("chunk_max_bytes")

    def _cap(self, key: str) -> int | None:
        value = self.table.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"transcripts.{key} must be an integer number of bytes, got {value!r}")
        if value <= 0:
            # Zero reads as "unset" while rejecting every record; a cap has no "off" value.
            raise ConfigError(f"transcripts.{key} must be positive, got {value!r}")
        return value


def _positive_session_seconds(seconds: int) -> int:
    if seconds <= 0:
        raise ValueError(f"auth.session_seconds must be a positive integer, got {seconds}")
    return seconds


@domain_model
@dataclass(frozen=True)
class Auth:
    """The ``[auth]`` table — runner-local role resolution, keyed by hub username."""

    table: Table

    @classmethod
    def of(cls, view: ConfigView | None) -> Auth:
        return cls(Table.of(view))

    @property
    def superuser(self) -> str | None:
        return self.table.word("superuser")

    @property
    def hub_role_default(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        return self.table.word("hub_role_default") or DEFAULT_AUTH_HUB_ROLE

    @property
    def users(self) -> tuple[tuple[str, str], ...]:
        return self.table.pairs("users")

    @property
    def session_seconds(self) -> int:
        """Seconds a runner-page sign-in lasts; a positive whole number."""
        return _positive_session_seconds(self.table.count("session_seconds", DEFAULT_AUTH_SESSION_SECONDS))


@domain_model
@dataclass(frozen=True)
class HostWorkspace:
    """One ``[[workspace]]``: a root and the environments it names within it, and its standing prompt — three source
    knobs, one effective value (:meth:`resolved_prompt`)."""

    id: str
    root: str = ""
    provider: str = "winter"
    envs: tuple[str, ...] = DEFAULT_ENV_POOL
    max_environments: int = DEFAULT_MAX_ENVIRONMENTS
    repos: tuple[WorkspaceRepo, ...] = ()
    base_branch: str = DEFAULT_BASE_BRANCH
    prompt: str = ""
    prompt_file: str = ""
    #: A packaged workspace-prompt sample, by name; exclusive with the two above.
    prompt_package: str = ""
    #: Each git call's timeout; ``None`` keeps the provider's own.
    git_timeout_seconds: float | None = None
    winter_timeout_seconds: float = DEFAULT_WINTER_TIMEOUT_SECONDS

    def settings(self, host_root: Path) -> WorkspaceSettings:
        """The provider's inputs, with relative roots resolved against ``host_root``."""
        path = Path(self.root) if self.root else host_root / "workspace"
        return WorkspaceSettings(
            provider=self.provider,
            root=host_root,
            workspace_root=self.root,
            effective_workspace_root=str((path if path.is_absolute() else host_root / path).resolve()),
            repos=self.repos,
            max_environments=self.max_environments,
            base_branch=self.base_branch,
            env_pool=self.envs,
            git_timeout_seconds=self.git_timeout_seconds,
            winter_timeout_seconds=self.winter_timeout_seconds,
        )

    def resolved_prompt(self, host_root: Path) -> str:
        """The effective static workspace prompt, resolved from its three knobs.

        ``prompt_package`` names a packaged sample and is exclusive with the other two, which keep their
        file-wins-over-inline precedence; a configured-but-missing sample or file raises, while all three empty is
        valid and returns ``""``. A relative ``prompt_file`` resolves against ``host_root``."""
        if self.prompt_package:
            self._sole_prompt_knob()
            try:
                return PACKAGED.text(self.prompt_package)
            except UnknownWorkspacePromptSample as exc:
                packaged = ", ".join(PACKAGED.names) or "none"
                raise ConfigError(
                    f"workspace {self.id}: prompt_package names no packaged sample: "
                    f"{self.prompt_package} (packaged: {packaged})"
                ) from exc
        if self.prompt_file:
            path = Path(self.prompt_file)
            if not path.is_absolute():
                path = host_root / path
            if not path.exists():
                raise ConfigError(f"workspace {self.id}: prompt_file does not exist: {path}")
            return path.read_text()
        return self.prompt

    def prompt_source(self) -> str:
        """Which knob :meth:`resolved_prompt` resolves from, in its precedence."""
        if self.prompt_package:
            return f'package "{self.prompt_package}"'
        if self.prompt_file:
            return f"file {self.prompt_file}"
        return "inline prompt" if self.prompt else "none"

    def _sole_prompt_knob(self) -> None:
        """Reject a named sample set alongside either text knob — the pair has no precedence rule."""
        conflicts = [name for name, value in (("prompt_file", self.prompt_file), ("prompt", self.prompt)) if value]
        if conflicts:
            raise ConfigError(
                f"workspace {self.id}: prompt_package is exclusive with {', '.join(conflicts)} — set one of them"
            )


def bound_workspaces(
    declared: tuple[HostWorkspace, ...], bindings: tuple[ProjectBinding, ...] | None
) -> tuple[HostWorkspace, ...]:
    """Each of ``declared`` that ``bindings`` name, in binding order; ``declared``'s first when they name none."""
    by_id = {workspace.id: workspace for workspace in declared}
    bound = dict.fromkeys(binding.workspace for binding in bindings or () if binding.workspace in by_id)
    return tuple(by_id[workspace_id] for workspace_id in bound) or declared[:1]


def bound_workspace_ids(bindings: tuple[ProjectBinding, ...] | None) -> tuple[str, ...]:
    """The workspace each of ``bindings`` names, in binding order, declared or not."""
    return tuple(dict.fromkeys(binding.workspace for binding in bindings or ()))


@domain_model
@dataclass(frozen=True)
class ProjectBinding:
    """One ``[[runner]] projects`` binding: a project and the workspace it runs in. The runner's agents are shared
    by every binding: :attr:`RunnerConfig.agents`."""

    project: str
    workspace: str


@domain_model
@dataclass(frozen=True)
class RunnerConfig:
    """Resolved runner runtime configuration."""

    root: Path
    db_url: str
    worker_scratch_root: Path | None = None
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    # Reconciliation-loop seams.
    hub_url: str = DEFAULT_HUB_URL
    #: This runner's display name at the hub — not unique, and never its identity.
    name: str = DEFAULT_RUNNER_NAME
    #: The hub-minted id the host file's ``[[runner]]`` names; the runner's store binds to it before anything runs.
    runner_id: str | None = None
    #: The resolved hub bearer token (see :attr:`token_env` for its variable); empty is a valid state.
    hub_token: str = field(default="", repr=False)
    #: Names the env var carrying the session-signing secret; :attr:`session_secret` is the
    #: resolved bytes, empty when the variable is unset.
    session_secret_env: str = DEFAULT_SESSION_SECRET_ENV
    session_secret: bytes = field(default=b"", repr=False)
    #: Every workspace the host serves, in file order; a config built without a host file serves none.
    workspaces: tuple[HostWorkspace, ...] = ()
    #: `[harness] autonomy`, the runner-wide approval posture each harness binding translates.
    autonomy: Autonomy = Autonomy.Dangerous
    #: Where :attr:`autonomy`'s posture comes from: a binding's legacy override, `[harness] autonomy`, or `"default"`.
    autonomy_source: str = "default"
    #: `[harness] config_dir`, the operator-owned harness-config bundle; `None` is no bundle.
    harness_config_dir: Path | None = None
    #: Every harness binding's own config section, in catalog order.
    harness_sections: HarnessSections = field(default_factory=HarnessSections.defaults)
    #: Node NAMES this runner imposes a human gate on; reloaded every tick.
    gates: tuple[str, ...] = ()
    #: The projects this runner serves, by id or slug, sent at every registration. ``None`` — no
    #: ``projects`` key — declares nothing, so the hub keeps the declaration it holds; ``()`` — an
    #: explicit ``projects = []`` — serves none.
    projects: tuple[str, ...] | None = None
    #: The override of the baked-in preamble, prepended ahead of the
    #: workspace prompt; empty resolves to the baked default.
    runner_prompt: str = ""
    runner_prompt_file: str = ""
    #: The runner's own mark, at most one of the two set: an emoji, or the path of an image file.
    mark_emoji: str | None = None
    mark_icon_file: str | None = None
    #: Where the harness writes session transcripts; read from the toml, never
    #: re-read from the environment live, so a changed env var needs a re-``init``.
    transcripts_root: str = ""
    #: Per-record cap and per-chunk budget overrides (``[transcripts]``);
    #: ``None`` keeps `transcript_pump`'s own defaults, which own the values.
    transcript_record_max_bytes: int | None = None
    transcript_chunk_max_bytes: int | None = None
    #: The transcript outbound lane's own switch (``[transcripts] ship``);
    #: off by default — the pump enqueues no delta while this is ``False``.
    transcripts_ship: bool = False
    #: This runner's selection policy over the peeked ready queue (``[queue] strict``);
    #: off by default reaches past a marked head for the first unmarked
    #: entry, ``True`` holds at a marked head and yields no entry instead.
    queue_strict: bool = False
    #: The per-chunk spend cap; ``None`` means no cap. A chunk reaching it
    #: parks ``needs_human`` at its next step boundary.
    chunk_cap_usd: float | None = None
    #: The runner-wide spend ceiling; ``None`` means none. Crossing it engages
    #: the local pause brake, and there is no auto-unpause once the window drops back under.
    runner_ceiling_usd: float | None = None
    #: The runner ceiling's rolling window length in hours — unused while
    #: :attr:`runner_ceiling_usd` is ``None``.
    runner_ceiling_window_hours: float = DEFAULT_RUNNER_CEILING_WINDOW_HOURS
    #: The declared subscription this runner names — none or one — which it samples and reports.
    subscriptions: tuple[SubscriptionDeclaration, ...] = ()
    #: The projects this runner serves, each bound to a workspace of its host in file order;
    #: sent at every registration beside :attr:`projects`. ``None`` — a config built without a host file — sends none.
    bindings: tuple[ProjectBinding, ...] | None = None
    #: How many agents this runner runs at once, shared by every binding: ``[[runner]] agents``. ``0`` — a config
    #: built without a host file — runs none.
    agents: int = 0
    #: The throttles the gate asks beside the subscription floor; ``None`` configures none.
    throttle: ThrottleSettings | None = None
    #: The session-context warn line; ``None`` disables the lane — nothing is sampled, nothing gated.
    context_warn_tokens: int | None = None
    #: How often a running lease's context is re-read — unused while the lane is off.
    context_sample_interval_seconds: int = DEFAULT_CONTEXT_SAMPLE_INTERVAL_SECONDS
    #: How long a lost or hung judgement elicitation may go, from its first launch, before it is relaunched or given
    #: up (``[judgement] verdict_stale_after_seconds``).
    judgement_verdict_stale_after_seconds: int = DEFAULT_VERDICT_STALE_AFTER_SECONDS
    #: How many trailing characters of a check's combined output its evidence keeps
    #: (``[judgement] check_output_chars``).
    judgement_check_output_chars: int = DEFAULT_CHECK_OUTPUT_CHARS
    #: The provider-overload backoff: the first wait, its ceiling, and the streak that falls through.
    overload_backoff_base_seconds: int = DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS
    overload_backoff_cap_seconds: int = DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS
    overload_attempts: int = DEFAULT_OVERLOAD_ATTEMPTS
    #: How long a fresh spawn waits for its session id (``[harness] identity_timeout_seconds``).
    harness_identity_timeout_seconds: float = declared_identity_timeout_seconds()
    #: The declared extension to the worker spawn-environment allowlist — a
    #: worker's env is that allowlist, never a full ``os.environ`` copy.
    worker_env_passthrough: tuple[str, ...] = ()
    #: The worker-only values (``[worker] env``), which no tool child takes; none states a refused name.
    worker_env_values: tuple[tuple[str, str], ...] = ()
    #: The absolute file of worker-only ``KEY=VALUE`` lines (``[worker] env_file``), read at each worker launch.
    worker_env_file: str | None = None
    #: Absolute directories (``~`` expanded at load) led onto every worker's ``PATH`` ahead of the daemon's own.
    worker_path_prepend: tuple[str, ...] = ()
    node_defaults: RunnerNodeDefaults = field(default_factory=RunnerNodeDefaults)
    #: Absolute path of the shell every worker's Bash tool runs under (``[worker] shell``).
    worker_shell: str = DEFAULT_WORKER_SHELL
    #: Every browser-reachable origin this runner answers on, authored as `public_url` — one URL or
    #: a list; first is canonical, empty registers no federation identity.
    public_urls: tuple[str, ...] = ()
    #: The hub username naming this runner's own sovereign — config-only,
    #: never assignable through a JWT claim.
    auth_superuser: str | None = None
    #: The fallback role for a hub identity with no `[auth.users]` override —
    #: `"mirror"` reproduces the hub's claim, a fixed role floors every unmatched identity.
    auth_hub_role_default: str = DEFAULT_AUTH_HUB_ROLE
    #: Per-username role overrides, keyed on the JWT's `username` claim only,
    #: never `email`, which is mutable and may be null.
    auth_users: tuple[tuple[str, str], ...] = ()
    #: Seconds a runner-page sign-in lasts (`[auth] session_seconds`).
    auth_session_seconds: int = DEFAULT_AUTH_SESSION_SECONDS
    #: The reverse-proxy trust set — addresses or CIDRs whose
    #: `X-Forwarded-Proto` is honored; empty ignores the header from every peer.
    trusted_proxies: tuple[str, ...] = ()
    #: How long (days) a worker's captured stdout/stderr survive after being written, before
    #: the periodic sweep prunes them (``[worker_stdout] retention_days``) —
    #: independent of lease release, which leaves them in place.
    worker_stdout_retention_days: int = DEFAULT_WORKER_STDOUT_RETENTION_DAYS
    #: The ``[retention]`` windows, in days, the periodic sweep prunes each store lane past.
    outbound_retention_days: int = DEFAULT_OUTBOUND_RETENTION_DAYS
    heartbeat_retention_days: int = DEFAULT_HEARTBEAT_RETENTION_DAYS
    execution_observation_retention_days: int = DEFAULT_EXECUTION_OBSERVATION_RETENTION_DAYS
    usage_sample_retention_days: int = DEFAULT_USAGE_SAMPLE_RETENTION_DAYS
    credential_renewal_retention_days: int = DEFAULT_CREDENTIAL_RENEWAL_RETENTION_DAYS
    shutdown_drain_seconds: float = DEFAULT_SHUTDOWN_DRAIN_SECONDS
    #: The ``[workers]`` cutoffs a tick judges a lease's silence and stall with.
    hung_after_seconds: int = DEFAULT_HUNG_AFTER_SECONDS
    no_progress_after_seconds: int = DEFAULT_NO_PROGRESS_AFTER_SECONDS
    #: Lease-trace sweep knobs; every field at its default when ``[tracing]`` is absent.
    tracing: RunnerTracingConfig = field(default_factory=RunnerTracingConfig)
    #: The host's ``[flags]`` overrides — flag name to on or off; matched to the registry at composition.
    flags: Mapping[str, bool] = field(default_factory=dict[str, bool])
    #: The ``[flags]`` as the host's load resolved them, applied by composition.
    flag_resolution: FlagResolution | None = None
    #: The guarded keys the host's file carried while their flag was off.
    held_keys: tuple[HeldKey, ...] = ()
    #: The flag registry the host's load resolved against; a config built in code knows no flags unless given one.
    flag_registry: FlagRegistry = field(default_factory=FlagRegistry)
    #: Whether the host's load read its file strictly, which later loads in the same process repeat.
    strict: bool = False

    def settings_values(self) -> dict[str, object]:
        """Project parser-owned defaults in the record's wire vocabulary."""
        throttle = self.throttle
        pace = throttle.pace if throttle else None
        schedule = throttle.schedule if throttle else None
        budget = throttle.budget if throttle else None
        utilization = throttle.utilization if throttle else None
        return {
            "id": self.runner_id,
            "name": self.name,
            "subscription": self.subscriptions[0].slug if self.subscriptions else None,
            "projects": [{"project": b.project, "workspace": b.workspace} for b in self.bindings or ()],
            "agents": self.agents,
            "gates": list(self.gates),
            "runner_prompt": self.runner_prompt,
            "runner_prompt_file": self.runner_prompt_file,
            "transcripts_root": self.transcripts_root,
            "mark.emoji": self.mark_emoji,
            "mark.icon_file": self.mark_icon_file,
            "harness.autonomy": self.autonomy.value,
            "harness.config_dir": str(self.harness_config_dir) if self.harness_config_dir else None,
            "harness.identity_timeout_seconds": self.harness_identity_timeout_seconds,
            "worker.env_passthrough": list(self.worker_env_passthrough),
            "worker.env": dict(self.worker_env_values),
            "worker.env_file": self.worker_env_file,
            "worker.path_prepend": list(self.worker_path_prepend),
            "worker.shell": self.worker_shell,
            "node_defaults.retries_max": self.node_defaults.retries_max,
            "node_defaults.checks_timeout_seconds": self.node_defaults.checks_timeout_seconds,
            "node_defaults.time_limit_seconds": self.node_defaults.time_limit_seconds,
            "node_defaults.nudges": self.node_defaults.nudges,
            "queue.strict": self.queue_strict,
            "cost.chunk_cap_usd": self.chunk_cap_usd,
            "cost.runner_ceiling_usd": self.runner_ceiling_usd,
            "cost.window_hours": self.runner_ceiling_window_hours,
            "throttle.pace.window": pace.window if pace else None,
            "throttle.pace.lead_pct": pace.lead_pct if pace else DEFAULT_PACE_LEAD_PCT,
            "throttle.pace.taper": [{"from_pct": step.from_pct, "lead_pct": step.lead_pct} for step in pace.taper]
            if pace
            else [],
            "throttle.schedule.days": [DAY_NAMES[day] for day in schedule.days] if schedule else None,
            "throttle.schedule.hours": [
                f"{span.start_minute // 60:02d}:{span.start_minute % 60:02d}-"
                f"{span.end_minute // 60:02d}:{span.end_minute % 60:02d}"
                for span in schedule.spans
            ]
            if schedule
            else None,
            "throttle.utilization.below_pct": utilization.below_pct if utilization else None,
            "throttle.utilization.windows": utilization.windows if utilization else None,
            "throttle.budget.usd": budget.usd if budget else None,
            "throttle.budget.window_hours": budget.window_hours if budget else DEFAULT_BUDGET_WINDOW_HOURS,
            "throttle.on_decline": throttle.on_decline.value if throttle else HoldOrRelease.HOLD.value,
            "throttle.on_usage_limit": throttle.on_usage_limit.value if throttle else HoldOrRelease.HOLD.value,
            "context.warn_tokens": self.context_warn_tokens,
            "context.sample_interval_seconds": self.context_sample_interval_seconds,
            "judgement.verdict_stale_after_seconds": self.judgement_verdict_stale_after_seconds,
            "judgement.check_output_chars": self.judgement_check_output_chars,
            "overload.backoff_base_seconds": self.overload_backoff_base_seconds,
            "overload.backoff_cap_seconds": self.overload_backoff_cap_seconds,
            "overload.attempts": self.overload_attempts,
            **{key: value for section in self.harness_sections for key, value in section.settings_values().items()},
        }

    def worker_env(self, tracing: TracingSettings) -> AllowlistedEnv:
        """The one allowlisted env every runner-spawned child is built from
        (``bzh:worker-env-allowlist``) — the sole accessor a composition root reads instead
        of constructing an :class:`AllowlistedEnv` from the raw fields itself. ``tracing`` is the runner's own
        tracing decision, which decides whether the exporter-configuration names are withheld."""
        # `WINTER_OTEL_*` is withheld unconditionally: the runner alone hands winter its exporter, and only under
        # `worker_programs`, so a passed-through value would skip the receiver's lease check and redaction.
        dropped = {
            *self.dropped_otel_passthrough(tracing),
            *self.dropped_model_override_passthrough(),
            *(n for n in self.worker_env_passthrough if n.startswith(WINTER_OTEL_PREFIX)),
        }
        passthrough = tuple(name for name in self.worker_env_passthrough if name not in dropped)
        return AllowlistedEnv.of(
            passthrough,
            path_prepend=self.worker_path_prepend,
            shell=self.worker_shell,
            values=dict(self.worker_env_values),
            env_file=self.worker_env_file,
            refusal=worker_env_refusal,
            withhold_otel=tracing.enabled(),
        )

    def tool_env(self, tracing: TracingSettings) -> ChildEnv:
        """The tool profile every runner-launched tool child (``git``, ``winter``, checks, probes) is built from —
        :meth:`worker_env`'s allowlist without the per-spawn identity."""
        return self.worker_env(tracing).tool()

    def dropped_otel_passthrough(self, tracing: TracingSettings) -> tuple[str, ...]:
        """The ``OTEL_*`` and ``WINTER_OTEL_*`` names in ``[worker] env_passthrough`` that are withheld from every
        worker while ``tracing`` is on — a worker must never inherit the runner's exporter configuration or
        credentials."""
        if not tracing.enabled():
            return ()
        return tuple(name for name in self.worker_env_passthrough if name.startswith(("OTEL_", WINTER_OTEL_PREFIX)))

    def dropped_model_override_passthrough(self) -> tuple[str, ...]:
        """The ``ANTHROPIC_MODEL``-family names in ``[worker] env_passthrough``, withheld from every child: they
        override the model a resumed session restores. Dropped rather than refused, so an existing host file loads."""
        return tuple(name for name in self.worker_env_passthrough if is_model_override(name))

    @property
    def missing_worker_path_prepend_entries(self) -> tuple[str, ...]:  # ast-grep-ignore: bzh:property-delegates
        """Every configured ``[worker] path_prepend`` entry absent on disk right now; a missing
        entry never contributes to a spawned child's ``PATH``."""
        return tuple(entry for entry in self.worker_path_prepend if not Path(entry).exists())

    @property
    def public_origins(self) -> PublicOrigins:
        """Every origin this runner answers on, in declaration order."""
        return PublicOrigins.of(*self.public_urls)

    @property
    def public_url(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        """The canonical origin — the first declared; empty when none is declared."""
        return self.public_origins.canonical or ""

    @property
    def role_policy(self) -> RolePolicy:
        """The ``[auth]`` role precedence: superuser, per-user roles, then the hub-role default."""
        return RolePolicy(
            superuser=self.auth_superuser, users=self.auth_users, hub_role_default=self.auth_hub_role_default
        )

    @property
    def redirect_uris(self) -> tuple[str, ...]:
        """The redirect URIs this runner presents to the hub's IdP authorize endpoint — one
        per declared origin, derived from :attr:`public_origins`, never independently configured."""
        return self.public_origins.callback_uris(CALLBACK_PATH)

    @property
    def data_dir(self) -> Path:
        return HostLayout(self.root).data_dir

    def harness_settings(self, tracing: TracingSettings) -> HarnessSettings:
        """The runner-wide values every harness binding is built from, its worker env under ``tracing``."""
        return HarnessSettings(
            root=self.root,
            autonomy=self.autonomy,
            config_dir=self.harness_config_dir,
            worker_env=self.worker_env(tracing),
            transcripts_root=self.transcripts_root,
            sections=self.harness_sections,
            runner_id=self.served_id(),
        )

    @property
    def bound_workspaces(self) -> tuple[HostWorkspace, ...]:
        """Each declared workspace this runner's bindings name, in binding order; the host's first when they name
        none."""
        return bound_workspaces(self.workspaces, self.bindings)

    @property
    def home_workspace(self) -> HostWorkspace:
        """The workspace this runner is reported and addressed by as such (:func:`home_workspace_id`); raises
        :class:`ConfigError` when the host declares none this runner could be addressed by."""
        return _home_workspace(self.workspaces, self.bound_workspace_ids)

    @property
    def bound_workspace_ids(self) -> tuple[str, ...]:
        """The workspace each of this runner's bindings names, in binding order, declared or not."""
        return bound_workspace_ids(self.bindings)

    @property
    def socket_path(self) -> Path:
        """The local API's unix socket in the host directory; filesystem permissions are its access control."""
        return HostLayout(self.root).socket_path

    @property
    def local_api_url(self) -> str:
        """The runner's own base on its host's TCP door, ``http://<host>:<port>/runners/<runner_id>`` — the one
        derivation of the ``WR_WORKER_URL`` a worker or taken-over session is handed, shared by the loop
        context and the takeover service so the two cannot drift."""
        return f"http://{self.host}:{self.port}{runner_prefix(self.served_id())}"

    def served_id(self) -> str:
        """The id a host serves this runner under: its hub-minted id, or — for a runner not yet joined, which only an
        offline build holds — its name."""
        return self.runner_id or self.name

    def resolved_runner_prompt(self) -> str:
        """The effective override for the built-in preamble, from its two knobs.

        Mirrors :meth:`HostWorkspace.resolved_prompt`: the file knob wins when set, and a
        configured-but-missing file raises. Both empty returns ``""``, which the preamble
        renderer reads as "use the baked default", never as an absent layer."""
        if self.runner_prompt_file:
            path = Path(self.runner_prompt_file)
            if not path.is_absolute():
                path = self.root / path
            if not path.exists():
                raise ConfigError(f"runner_prompt_file does not exist: {path}")
            return path.read_text()
        return self.runner_prompt

    def resolved_subscriptions(self) -> tuple[SubscriptionDeclaration, ...]:
        """The subscriptions this runner names — what every reader samples, reports and lists. A runner naming none
        declares, samples and reports none."""
        return self.subscriptions

    def auth_headers(self) -> dict[str, str]:
        """The outbound ``Authorization`` header every runner->hub call carries.

        One credential path for every outbound call rather than a header built per call
        site. Empty when :attr:`hub_token` is unset."""
        if not self.hub_token:
            return {}
        return {"Authorization": f"Bearer {self.hub_token}"}


def _home_workspace(workspaces: Sequence[HostWorkspace], bound: Sequence[str]) -> HostWorkspace:
    by_id = {workspace.id: workspace for workspace in workspaces}
    home = by_id.get(home_workspace_id(bound, tuple(by_id)))
    if home is None:
        raise ConfigError("the host declares no workspace")
    return home
