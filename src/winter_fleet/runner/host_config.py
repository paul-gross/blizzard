"""The host's configuration — ``winter-host.toml`` read, validated, and projected onto the
:class:`~winter_fleet.runner.config.RunnerConfig` every downstream reader takes.

``HostConfig.load`` sorts every error into the host's or one runner's. A host error refuses the file and
names every offending entry; a runner error halts that runner alone — :meth:`HostConfig.projections`
answers a :class:`HaltedRunner` for it and leaves its siblings projected."""

from __future__ import annotations

import json
import math
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Never, cast

from winter_fleet.foundation.config_keys import ConfigRegistry, ConfigView, DurablePath, InvalidConfigValue
from winter_fleet.foundation.flags import (
    FlagRegistry,
    FlagResolution,
    HeldKey,
    held_keys,
    parse_overrides,
    resolve_for_keys,
)
from winter_fleet.foundation.forwarded import TrustedProxies
from winter_fleet.foundation.marks import MarkConflict, MarkRefused, parse_emoji, require_one_mark
from winter_fleet.foundation.roles import collaborator, domain_model
from winter_fleet.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from winter_fleet.foundation.setting_names import SettingConflict, token_setting
from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.runner.config import (
    DEFAULT_AUTH_HUB_ROLE,
    DEFAULT_BASE_BRANCH,
    DEFAULT_CHECK_OUTPUT_CHARS,
    DEFAULT_ENV_POOL,
    DEFAULT_HOST,
    DEFAULT_HUB_TIMEOUT_SECONDS,
    DEFAULT_HUB_URL,
    DEFAULT_MAX_ENVIRONMENTS,
    DEFAULT_PORT,
    DEFAULT_RUNNER_NAME,
    DEFAULT_SESSION_SECRET_ENV,
    DEFAULT_TICK_SECONDS,
    DEFAULT_VERDICT_STALE_AFTER_SECONDS,
    DEFAULT_WINTER_TIMEOUT_SECONDS,
    ENV_ENV_PASSTHROUGH,
    ENV_GATES,
    ENV_HOST,
    ENV_HUB_URL,
    ENV_PORT,
    ENV_PUBLIC_URL,
    ENV_RUNNER_PROMPT,
    ENV_TRANSCRIPTS_ROOT,
    SCAFFOLD_AGENTS,
    SCAFFOLD_PROJECTS,
    Auth,
    Context,
    HostWorkspace,
    ProjectBinding,
    Queue,
    Retention,
    RunnerConfig,
    Spend,
    SubscriptionDeclaration,
    Throttle,
    Transcripts,
    Workers,
    WorkerStdout,
    effective_autonomy_source,
    expanded_path_prepend,
    parse_autonomy,
    parse_harness_config_dir,
    parsed_worker_shell,
    refuse_heartbeat_retention_within_hung_cutoff,
    resolve_session_secret,
    scaffold_environ,
    workspace_repos,
)
from winter_fleet.runner.config_keys import HOST_REGISTRY, RUNNER_HOME_KEYS
from winter_fleet.runner.config_table import ConfigError, Table, decode_host_text
from winter_fleet.runner.environments.factory import WORKSPACE_PROVIDERS, WorkspaceLaunch, build_workspace_provider
from winter_fleet.runner.harness.adapter import declared_identity_timeout_seconds
from winter_fleet.runner.harness.declaration import RunnerPathKey
from winter_fleet.runner.harness.wiring import HARNESS_SECTION_KINDS, HarnessSections, worker_env_refusal
from winter_fleet.runner.host_layout import (
    DATA_DIRNAME,
    HOST_CONFIG_FILENAME,
    LEGACY_CONFIG_FILENAME,
    WORKER_SCRATCH_DIRNAME,
    HostLayout,
    migrate_remedy,
)
from winter_fleet.runner.host_records.model import HostRecord
from winter_fleet.runner.host_records.prompt import EffectiveWorkspacePrompt
from winter_fleet.runner.hosting.graduation import Graduation
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hosting.roster import HostRoster
from winter_fleet.runner.hub.sealed_tokens import StoredToken, StoredTokenState
from winter_fleet.runner.hub.token_file import ENV_FILENAME, assigned_token
from winter_fleet.runner.leases.overload import (
    DEFAULT_OVERLOAD_ATTEMPTS,
    DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS,
    DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS,
)
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.lifecycle.shutdown_drain import DEFAULT_SHUTDOWN_DRAIN_SECONDS
from winter_fleet.runner.loop.mode import LoopMode
from winter_fleet.runner.marks.model import MarkSetting
from winter_fleet.runner.process.child_env import is_env_name
from winter_fleet.runner.public_origins import PublicOrigins
from winter_fleet.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC, SAMPLED_PROVIDERS
from winter_fleet.runner.throttle.settings import DAY_NAMES, HoldOrRelease, ThrottleSettings
from winter_fleet.runner.tracing.config import RunnerTracingConfig
from winter_fleet.runner.transcripts.caps import CHUNK_TRANSCRIPT_MAX_BYTES, TRANSCRIPT_RECORD_MAX_BYTES

#: The graduation procedure a directory that has not graduated is pointed at.
GRADUATION_PROCEDURE = "docs/upgrade.md"

#: What a scaffolded host declares for the plan today's scaffold synthesizes.
SCAFFOLD_SUBSCRIPTION = SubscriptionDeclaration(slug="anthropic", name="Anthropic", provider=PROVIDER_ANTHROPIC)
#: The workspace ``init``'s scaffolded runner binds its projects to; the scaffold declares no such workspace.
_SCAFFOLD_WORKSPACE_ID = "workspace-local"


class _Placement(StrEnum):
    """Where graduation places a key of the flat runner file."""

    HOST = "host"
    WORKSPACE = "workspace"
    RUNNER = "runner"
    CONSUMED = "consumed"


@domain_model
@dataclass(frozen=True)
class _LegacyKey:
    """One flat-runner-file key's placement: where it goes, its name there when that is a ``[[workspace]]``, and —
    for a key with no home under a host — the prose naming what replaced it."""

    placement: _Placement
    home: str = ""
    retired: str = ""


#: Every flat-runner-file key graduation treats specially; a key absent here graduates into the ``[[runner]]`` as is.
#: The retired prose, the graduated maps and the top-level ``[[workspace]]`` refusals all derive from this one table.
_LEGACY_KEYS: Mapping[str, _LegacyKey] = {
    "hub_url": _LegacyKey(_Placement.HOST),
    "host": _LegacyKey(_Placement.HOST),
    "port": _LegacyKey(_Placement.HOST),
    "public_url": _LegacyKey(_Placement.HOST),
    "trusted_proxies": _LegacyKey(_Placement.HOST),
    "session_secret_env": _LegacyKey(_Placement.HOST),
    "auth": _LegacyKey(_Placement.HOST),
    "tracing": _LegacyKey(_Placement.HOST),
    "transcripts": _LegacyKey(_Placement.HOST),
    "worker_stdout": _LegacyKey(_Placement.HOST),
    "workers": _LegacyKey(_Placement.HOST),
    "retention": _LegacyKey(_Placement.HOST),
    "host_token": _LegacyKey(_Placement.HOST),
    "hub_tokens": _LegacyKey(
        _Placement.HOST,
        retired="a runner's hub token sealed in the host store, set with `winter-fleet runner token set`",
    ),
    "subscription": _LegacyKey(_Placement.HOST),
    "workspace_id": _LegacyKey(_Placement.WORKSPACE, "id", "`[[workspace]] id`"),
    "workspace_root": _LegacyKey(_Placement.WORKSPACE, "root", "`[[workspace]] root`"),
    "workspace_provider": _LegacyKey(_Placement.WORKSPACE, "provider", "`[[workspace]] provider`"),
    "workspace_envs": _LegacyKey(_Placement.WORKSPACE, "envs", "`[[workspace]] envs`"),
    "workspace_repo": _LegacyKey(_Placement.WORKSPACE, "repo", "`[[workspace.repo]]`"),
    "workspace_prompt": _LegacyKey(_Placement.WORKSPACE, "prompt", "`[[workspace]] prompt`"),
    "workspace_prompt_file": _LegacyKey(_Placement.WORKSPACE, "prompt_file", "`[[workspace]] prompt_file`"),
    "workspace_prompt_package": _LegacyKey(_Placement.WORKSPACE, "prompt_package", "`[[workspace]] prompt_package`"),
    "max_environments": _LegacyKey(_Placement.WORKSPACE, "max_environments"),
    "base_branch": _LegacyKey(_Placement.WORKSPACE, "base_branch"),
    "db_url": _LegacyKey(_Placement.CONSUMED),
    "token_env": _LegacyKey(
        _Placement.CONSUMED,
        retired="a runner's hub token sealed in the host store, set with `winter-fleet runner token set`",
    ),
    "runner_id": _LegacyKey(
        _Placement.CONSUMED, retired="the runner's name is `[[runner]] name` and its hub id is `[[runner]] id`"
    ),
    "name": _LegacyKey(_Placement.RUNNER),
    "projects": _LegacyKey(_Placement.RUNNER),
    "max_agents": _LegacyKey(_Placement.RUNNER, retired="`[[runner]] agents`"),
    "external_subscription_usage": _LegacyKey(_Placement.HOST, retired="a `[[subscription]]` the runner names"),
}

#: Keys of the flat runner file that have no home under a host, with where graduation places each.
RETIRED_KEYS: Mapping[str, str] = {key: placed.retired for key, placed in _LEGACY_KEYS.items() if placed.retired}

#: The retired keys a ``[[runner]]`` refuses: each but ``hub_tokens``, a host-file table no runner ever carried.
_RUNNER_RETIRED_KEYS: Mapping[str, str] = {key: home for key, home in RETIRED_KEYS.items() if key != "hub_tokens"}

#: The flat runner file's keys that graduation moves into its one ``[[workspace]]``, by their name there.
GRADUATED_WORKSPACE_KEYS: Mapping[str, str] = {
    key: placed.home for key, placed in _LEGACY_KEYS.items() if placed.placement is _Placement.WORKSPACE
}

#: The flat runner file's keys that stay at the top of the host file, as they are.
_GRADUATED_HOST_KEYS = tuple(
    key for key, placed in _LEGACY_KEYS.items() if placed.placement is _Placement.HOST and not placed.retired
)


#: Every ``[[runner]]`` path key, the harness sections' with the runner's: what ``runner ingest`` copies and rewrites.
RUNNER_PATH_KEYS: tuple[RunnerPathKey, ...] = (
    RunnerPathKey(("runner_prompt_file",), "RunnerConfig.runner_prompt_file"),
    RunnerPathKey(("mark", "icon_file"), "RunnerConfig.mark_icon_file"),
    RunnerPathKey(("transcripts_root",), "RunnerConfig.transcripts_root"),
    RunnerPathKey(("harness", "config_dir"), "RunnerConfig.harness_config_dir"),
    RunnerPathKey(("worker", "env_file"), "RunnerConfig.worker_env_file"),
    *(key for kind in HARNESS_SECTION_KINDS for key in kind.path_keys),
)

#: Keys that belong to a ``[[workspace]]``, so are refused at the top level: every graduated workspace key but its id.
_WORKSPACE_HOME_KEYS = tuple(home for home in GRADUATED_WORKSPACE_KEYS.values() if home != "id")


class HostConfigError(ConfigError):
    """The host file is refused; :attr:`errors` names every offending entry."""

    def __init__(self, errors: tuple[str, ...]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


class TokenSource(StrEnum):
    """Where the host token resolved from, in the order it is looked for."""

    ENVIRONMENT = "environment"
    HOST_FILE = "host file"
    DOTENV = ".env"
    NONE = "none"


@domain_model
@dataclass(frozen=True)
class ResolvedToken:
    """A token and the source it came from."""

    value: str = field(default="", repr=False)
    source: TokenSource = TokenSource.NONE


def resolve_token(
    variable: str, *, environ: Mapping[str, str], from_file: str = "", dotenv_text: str = ""
) -> ResolvedToken:
    """The first of the process environment's ``variable``, the host file's value, and the ``.env``'s
    assignment of ``variable`` — each environment or ``.env`` read under the variable's deprecated name too.
    :class:`ConfigError` when its two names disagree."""
    setting = token_setting(variable)
    try:
        value = (setting.read(environ) if setting is not None else environ.get(variable)) or ""
        assigned = assigned_token(dotenv_text, variable)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc
    if value:
        return ResolvedToken(value, TokenSource.ENVIRONMENT)
    if from_file:
        return ResolvedToken(from_file, TokenSource.HOST_FILE)
    if assigned:
        return ResolvedToken(assigned, TokenSource.DOTENV)
    return ResolvedToken()


@domain_model
@dataclass(frozen=True)
class RunnerEntry:
    """One ``[[runner]]`` as authored. ``own`` carries the tables only a runner owns, parsed onto a
    :class:`RunnerConfig` the host's keys are projected over; it is ``None`` when they did not parse."""

    name: str
    id: str | None = None
    subscription: str | None = None
    bindings: tuple[ProjectBinding, ...] = ()
    own: RunnerConfig | None = None
    #: The runner errors found reading the entry; :meth:`HostConfig.projections` adds the host-dependent ones.
    errors: tuple[str, ...] = ()
    #: The actual file table, separate from parsed defaults, for per-key settings seeding.
    authored: ConfigView | None = field(default=None, repr=False, compare=False)


@domain_model
@dataclass(frozen=True)
class BuiltRunner:
    """A runner whose entry projected cleanly: its hub id, the config every reader takes, and its stored-token
    outcome, which the held token starts from."""

    id: str
    config: RunnerConfig
    token: StoredToken = field(default_factory=StoredToken.absent)
    #: The entry it projected from — a ``[[runner]]``, or the store's for a runner no file names; its settings reader
    #: is built over it.
    entry: RunnerEntry | None = field(default=None, repr=False, compare=False)


@domain_model
@dataclass(frozen=True)
class HostConfig:
    """Resolved host configuration."""

    root: Path
    db_url: str
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    loop: LoopMode = LoopMode.TIMED
    #: Seconds a timed host waits between passes, as the file states it; ``None`` when it states none.
    tick_seconds: float | None = None
    hub_timeout_seconds: float = DEFAULT_HUB_TIMEOUT_SECONDS
    shutdown_drain_seconds: float = DEFAULT_SHUTDOWN_DRAIN_SECONDS
    hub_url: str = DEFAULT_HUB_URL
    public_urls: tuple[str, ...] = ()
    trusted_proxies: tuple[str, ...] = ()
    session_secret_env: str = DEFAULT_SESSION_SECRET_ENV
    session_secret: bytes = field(default=b"", repr=False)
    auth: Auth = field(default_factory=lambda: Auth.of(None))
    tracing: RunnerTracingConfig = field(default_factory=RunnerTracingConfig)
    #: The ``[flags]`` overrides, laid onto every runner's config.
    flags: Mapping[str, bool] = field(default_factory=dict[str, bool])
    #: The ``[flags]`` as the load resolved them, applied by composition; ``None`` for a config built in code.
    flag_resolution: FlagResolution | None = None
    #: The guarded keys the file carried while their flag was off.
    held_keys: tuple[HeldKey, ...] = ()
    #: The flag registry the load resolved against; one built in code knows no flags unless given one.
    flag_registry: FlagRegistry = field(default_factory=FlagRegistry)
    #: Whether the load read the file strictly, which later loads in the same process repeat.
    strict: bool = False
    transcripts: Transcripts = field(default_factory=lambda: Transcripts.of(None))
    worker_stdout: WorkerStdout = field(default_factory=lambda: WorkerStdout.of(None))
    workers: Workers = field(default_factory=lambda: Workers.of(None))
    retention: Retention = field(default_factory=lambda: Retention.of(None))
    #: Authored scratch root, or None for the host-local default.
    worker_scratch_root: str | None = None
    #: The authored ``[tools]`` table, kept so a rewritten file carries it.
    tools: Table = field(default_factory=lambda: Table.of(None))
    #: The ``PATH`` prepend and environment passthrough the host's own tool children launch under, resolved at load.
    tool_path_prepend: tuple[str, ...] = ()
    tool_env_passthrough: tuple[str, ...] = ()
    #: The host's own credential, resolved from the environment, then the host file, then ``.env``.
    host_token: ResolvedToken = field(default_factory=ResolvedToken)
    #: The host's own mark, never laid over a runner's.
    mark: MarkSetting = field(default_factory=MarkSetting)
    subscriptions: tuple[SubscriptionDeclaration, ...] = ()
    workspaces: tuple[HostWorkspace, ...] = ()
    runners: tuple[RunnerEntry, ...] = ()
    #: Start-up warnings the file earns, as text.
    warnings: tuple[str, ...] = ()
    #: Why the runners' tool profiles disagree, held rather than refused for a load that defers the judgment to a
    #: store holding the host's own profile; ``None`` when they agree or the file declares ``[tools]``.
    tool_profile_conflict: str | None = None
    #: The file's document as the load read it, which the host's settings entries are laid over; ``None`` for a
    #: config built in code.
    authored: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)

    def settings_values(self) -> dict[str, object]:
        """Every host key's value in the effective configuration, in the record's wire vocabulary."""
        tracing = self.tracing
        return {
            "tick_seconds": self.tick_seconds if self.tick_seconds is not None else DEFAULT_TICK_SECONDS,
            "hub_timeout_seconds": self.hub_timeout_seconds,
            "shutdown_drain_seconds": self.shutdown_drain_seconds,
            "transcripts.ship": self.transcripts.ship,
            "transcripts.record_max_bytes": self.transcripts.record_max_bytes,
            "transcripts.chunk_max_bytes": self.transcripts.chunk_max_bytes,
            "worker_stdout.retention_days": self.worker_stdout.retention_days,
            "auth.session_seconds": self.auth.session_seconds,
            "workers.hung_after_seconds": self.workers.hung_after_seconds,
            "workers.no_progress_after_seconds": self.workers.no_progress_after_seconds,
            "retention.outbound_days": self.retention.outbound_days,
            "retention.heartbeat_days": self.retention.heartbeat_days,
            "retention.execution_observation_days": self.retention.execution_observation_days,
            "retention.usage_sample_days": self.retention.usage_sample_days,
            "retention.credential_renewal_days": self.retention.credential_renewal_days,
            "tracing.sweep_seconds": tracing.sweep_seconds,
            "tracing.settle_seconds": tracing.settle_seconds,
            "tracing.batch_limit": tracing.batch_limit,
            "tracing.max_lag_seconds": tracing.max_lag_seconds,
            "tracing.replay_max_window": tracing.replay_max_window,
            "tracing.worker_programs": tracing.worker_programs,
            "tracing.worker_program_services": dict(tracing.worker_program_services),
            "tracing.harness_telemetry": tracing.harness_telemetry,
            "tools.path_prepend": list(self.tool_path_prepend),
            "tools.env_passthrough": list(self.tool_env_passthrough),
            "mark.emoji": self.mark.emoji,
            "mark.icon_file": self.mark.icon_file,
        }

    @property
    def layout(self) -> HostLayout:
        return HostLayout(self.root)

    @property
    def default_db_url(self) -> str:
        return self.layout.default_db_url

    @property
    def config_path(self) -> Path:
        return self.root / HOST_CONFIG_FILENAME

    @property
    def data_dir(self) -> Path:
        return self.root / DATA_DIRNAME

    @property
    def resolved_worker_scratch_root(self) -> Path:
        return self._resolve_worker_scratch_root()

    def _resolve_worker_scratch_root(self) -> Path:
        return (self.root / (self.worker_scratch_root or WORKER_SCRATCH_DIRNAME)).resolve()

    def resolved_durable_paths(self) -> tuple[DurablePath, ...]:
        """The host's durable path registry resolved against its effective scratch root."""

        def resolve(entry: DurablePath) -> DurablePath:
            if entry.path == WORKER_SCRATCH_DIRNAME:
                path = self.resolved_worker_scratch_root
            elif entry.path.startswith(WORKER_SCRATCH_DIRNAME + "/"):
                path = self.resolved_worker_scratch_root / entry.path[len(WORKER_SCRATCH_DIRNAME) + 1 :]
            else:
                path = (self.root / entry.path).resolve()
            return replace(entry, path=str(path))

        return tuple(resolve(entry) for entry in HOST_REGISTRY.paths)

    def projections(self) -> tuple[BuiltRunner | HaltedRunner, ...]:
        """Each ``[[runner]]`` projected over no stored token, in file order, with no store read: what a runner the
        store does not yet hold halts with."""
        return tuple(self.project(entry, StoredToken.absent()) for entry in self.runners)

    def runner_problems(self, entry: RunnerEntry) -> list[str]:
        """The runner errors that leave it unbuilt: its own entry's, and the host's declarations show beside them.
        A binding or subscription the host does not serve is not among them (:meth:`binding_problems`)."""
        errors = list(entry.errors)
        errors.extend(self._unsampled_levers(entry))
        return errors

    def binding_problems(self, entry: RunnerEntry) -> list[str]:
        """Each workspace a binding names and the subscription the runner names that the host does not serve. A write
        of the runner's settings is refused while any stands; a running runner is not halted by one — it claims
        nothing through the binding and resolves as naming no subscription."""
        errors: list[str] = []
        declared = {subscription.slug for subscription in self.subscriptions}
        if entry.subscription is not None and entry.subscription not in declared:
            errors.append(f"names subscription {entry.subscription!r}, which the host does not declare")
        workspaces = {workspace.id for workspace in self.workspaces}
        for binding in entry.bindings:
            if binding.workspace not in workspaces:
                errors.append(
                    f"binds project {binding.project!r} to workspace {binding.workspace!r}, "
                    "which the host does not declare"
                )
        return errors

    def _unsampled_levers(self, entry: RunnerEntry) -> list[str]:
        """The sample-judging levers (pace, utilization) a runner configures without a sampled subscription — they
        could only ever say no. An undeclared subscription is reported on its own."""
        settings = entry.own.throttle if entry.own is not None else None
        if settings is None:
            return []
        judging = [name for name in ("pace", "utilization") if getattr(settings, name) is not None]
        if not judging:
            return []
        tables = " and ".join(f"throttle.{name}" for name in judging)
        if entry.subscription is None:
            return [f"{tables} judge a subscription's samples, but the runner names no subscription"]
        declared = {subscription.slug: subscription for subscription in self.subscriptions}
        subscription = declared.get(entry.subscription)
        if subscription is None or subscription.provider in SAMPLED_PROVIDERS:
            return []
        return [
            f"{tables} judge a subscription's samples, but subscription {subscription.slug!r} "
            f"(provider {subscription.provider!r}) is never sampled"
        ]

    def project(self, entry: RunnerEntry, token: StoredToken) -> BuiltRunner | HaltedRunner:
        """Project one entry over its stored-token outcome. A runner with no row halts; one whose row does not open
        is built with no token, so it refuses at its first identity check rather than registering under none."""
        errors = self.runner_problems(entry)
        if entry.id is None:
            errors.append("has no id")
        if token.state is StoredTokenState.ABSENT:
            errors.append(
                f"has no hub token: set it with `winter-fleet runner token set --runner {entry.name}` — "
                f"`winter-fleet runner init` adds the runner; for one `winter hub runner list --hub-url "
                f"{self.hub_url}` already shows, `winter hub runner enroll <id> --hub-url {self.hub_url}` prints "
                "its token"
            )
        if errors or entry.id is None or entry.own is None:
            return HaltedRunner(entry.name, entry.id, tuple(errors))
        return BuiltRunner(entry.id, self.config_for_runner(entry, entry.own, token.value), token, entry)

    def hosted_entry(self, runner_id: str | None, name: str) -> RunnerEntry:
        """The entry of a runner the store hosts and no ``[[runner]]`` names: an authored body holding only its ``id``
        and ``name``, which its stored settings entries are laid over — only its ``name`` for a runner its hub has not
        minted yet."""
        return parse_runner_entry(
            ConfigView.unchecked({"name": name} if runner_id is None else {"id": runner_id, "name": name}),
            name,
            root=self.root,
            db_url=self.db_url,
            path=self.config_path,
        )

    def sole_runner(self, runner: str | None = None) -> RunnerEntry:
        """The ``[[runner]]`` an offline verb acts on: the one ``runner`` names by name or id, else the host's only
        one. Raises when it holds none, when ``runner`` names none it holds, or when it holds several and ``runner``
        names none of them."""
        if not self.runners:
            raise HostConfigError((f"{self.layout.config_path} declares no [[runner]]",))
        held = ", ".join(entry.name for entry in self.runners)
        if runner is not None:
            for entry in self.runners:
                if runner in (entry.name, entry.id):
                    return entry
            raise HostConfigError((f"{self.layout.config_path} declares no runner {runner!r}; it holds {held}",))
        first, *others = self.runners
        if others:
            raise HostConfigError(
                (f"{self.layout.config_path} declares several runners ({held}); name one with --runner",)
            )
        return first

    def resolve_runner(self, roster: HostRoster | None, runner: str | None = None) -> RunnerEntry:
        """The runner a stopped-host verb acts on, by name or id, else the host's only one: a ``[[runner]]``, or a
        runner the store hosts that no ``[[runner]]`` names, by its stored ``name``. A ``[[runner]]`` the store holds
        retired yields to an active store-hosted runner of that name, or — with no ``runner`` — to the store's only
        one. ``roster`` is the store as read once, ``None`` when there is none to consult. Raises
        :class:`ConfigError` as :meth:`sole_runner` does when neither holds it."""
        try:
            declared = self.sole_runner(runner)
        except ConfigError:
            if roster is None or (found := self._sole_match(self._store_matches(roster, runner, None))) is None:
                raise
            return found
        if roster is None:
            return declared
        return self._sole_match(self._store_matches(roster, runner, declared)) or declared

    def _store_matches(self, roster: HostRoster, runner: str | None, declared: RunnerEntry | None) -> list[RunnerEntry]:
        """The active store-hosted runners ``runner`` may mean in place of ``declared`` — none while ``declared`` is a
        ``[[runner]]`` the store does not hold retired."""
        if declared is not None and declared.id not in roster.retired:
            return []
        named = {entry.id for entry in self.runners if entry.id is not None}
        stored = [
            self.hosted_entry(runner_id, roster.name_of(runner_id))
            for runner_id in roster.active
            if runner_id not in named
        ]
        if runner is not None:
            return [entry for entry in stored if runner in (entry.name, entry.id)]
        if declared is not None or not self.runners:
            return stored
        return []

    def _sole_match(self, matched: list[RunnerEntry]) -> RunnerEntry | None:
        if len(matched) > 1:
            held = ", ".join(f"{entry.name} ({entry.id})" for entry in matched)
            raise ConfigError(f"the store at {self.db_url} hosts several runners ({held}); name one with --runner")
        return matched[0] if matched else None

    def bindings_for(self, projects: tuple[str, ...], workspaces: tuple[str, ...]) -> tuple[ProjectBinding, ...]:
        """:func:`bindings_for` against the workspaces the host declares."""
        return bindings_for([workspace.id for workspace in self.workspaces], projects, workspaces)

    def runner_config(self, *, runner: str | None = None) -> RunnerConfig:
        """The config of the runner :meth:`sole_runner` picks, for an offline verb: projected whether or not it has
        joined its hub — no id, no token — and refused only for the errors its own entry holds."""
        entry = self.sole_runner(runner)
        errors = self.runner_problems(entry)
        if errors or entry.own is None:
            raise HostConfigError(tuple(f"runner {entry.name}: {error}" for error in errors))
        return self.config_for_runner(entry, entry.own, "")

    def config_for_runner(
        self,
        entry: RunnerEntry,
        own: RunnerConfig,
        hub_token: str,
    ) -> RunnerConfig:
        declared = {subscription.slug: subscription for subscription in self.subscriptions}
        # A subscription the host does not serve — retired, or never declared — resolves as naming none.
        named = declared.get(entry.subscription) if entry.subscription is not None else None
        chosen = (named,) if named is not None else ()
        return replace(
            self._shared(own),
            name=entry.name,
            runner_id=entry.id,
            hub_token=hub_token,
            projects=tuple(binding.project for binding in entry.bindings),
            bindings=entry.bindings,
            agents=own.agents,
            subscriptions=chosen,
        )

    def host_view(self) -> RunnerConfig:
        """The host's own keys on a :class:`RunnerConfig`, declaring every subscription — for the pieces a host
        builds before, or without, any runner: its listeners, tracing and workspaces."""
        base = RunnerConfig(root=self.root, db_url=self.db_url)
        view = self._shared(base)
        return replace(
            view,
            subscriptions=self.subscriptions,
            worker_path_prepend=self.tool_path_prepend,
            worker_env_passthrough=self.tool_env_passthrough,
        )

    def _shared(self, base: RunnerConfig) -> RunnerConfig:
        """``base`` with the host's keys laid over it, its declared workspaces among them."""
        shared = replace(
            base,
            db_url=self.db_url,
            host=self.host,
            port=self.port,
            hub_url=self.hub_url,
            shutdown_drain_seconds=self.shutdown_drain_seconds,
            session_secret_env=self.session_secret_env,
            session_secret=self.session_secret,
            transcripts_ship=self.transcripts.ship,
            transcript_record_max_bytes=self.transcripts.record_max_bytes,
            transcript_chunk_max_bytes=self.transcripts.chunk_max_bytes,
            public_urls=self.public_urls,
            auth_superuser=self.auth.superuser,
            auth_hub_role_default=self.auth.hub_role_default,
            auth_users=self.auth.users,
            auth_session_seconds=self.auth.session_seconds,
            trusted_proxies=self.trusted_proxies,
            worker_stdout_retention_days=self.worker_stdout.retention_days,
            hung_after_seconds=self.workers.hung_after_seconds,
            no_progress_after_seconds=self.workers.no_progress_after_seconds,
            outbound_retention_days=self.retention.outbound_days,
            heartbeat_retention_days=self.retention.heartbeat_days,
            execution_observation_retention_days=self.retention.execution_observation_days,
            usage_sample_retention_days=self.retention.usage_sample_days,
            credential_renewal_retention_days=self.retention.credential_renewal_days,
            worker_scratch_root=self.resolved_worker_scratch_root,
            tracing=self.tracing,
            flags=self.flags,
            flag_resolution=self.flag_resolution,
            held_keys=self.held_keys,
            flag_registry=self.flag_registry,
            strict=self.strict,
            workspaces=self.workspaces or base.workspaces,
        )
        return shared

    @classmethod
    def load(
        cls,
        root: Path,
        *,
        host: str | None = None,
        port: int | None = None,
        loop: LoopMode | None = None,
        flag_registry: FlagRegistry,
        strict: bool,
        key_registry: ConfigRegistry | None = None,
        defer_tool_agreement: bool = False,
    ) -> HostConfig:
        """Read a host directory's ``winter-host.toml``; overlay CLI host/port when given. A directory
        holding only the pre-host file, an uninitialised one, and every host error are refused.
        ``defer_tool_agreement`` holds the runners' disagreeing tool profiles on the config instead of refusing it."""
        root = root.resolve()
        layout = HostLayout(root)
        match layout.graduation():
            case Graduation.UNGRADUATED:
                raise HostConfigError(
                    (
                        f"{root} holds {LEGACY_CONFIG_FILENAME} and no {HOST_CONFIG_FILENAME}: it has not "
                        f"graduated to a host; follow the graduation procedure in {GRADUATION_PROCEDURE}",
                    )
                )
            case Graduation.UNINITIALISED:
                raise HostConfigError((f"{root} is not an initialized host (run `winter-fleet runner init {root}`)",))
            case Graduation.GRADUATED:
                pass
        path = layout.config_path
        try:
            raw = decode_host_text(path.read_text(), what=str(path))
        except (OSError, ConfigError) as exc:
            raise HostConfigError((f"{path} cannot be read: {exc}",)) from exc
        try:
            return parse(
                raw,
                layout=layout,
                host=host,
                port=port,
                loop=loop,
                flag_registry=flag_registry,
                strict=strict,
                key_registry=key_registry,
                defer_tool_agreement=defer_tool_agreement,
            )
        except InvalidConfigValue as exc:
            raise HostConfigError((str(exc),)) from exc

    @classmethod
    def load_for_store(
        cls,
        root: Path,
        *,
        host: str | None = None,
        port: int | None = None,
        loop: LoopMode | None = None,
        flag_registry: FlagRegistry,
        strict: bool,
        defer_tool_agreement: bool = False,
    ) -> HostConfig:
        """:meth:`load`, for a verb that opens the store without creating it: where the store is the default SQLite
        file and that file is absent, the directory is refused, naming ``migrate`` — which alone creates it, and
        adopts a pre-host ``runner.db`` first. A store named by ``db_url`` is left to the engine."""
        config = cls.load(
            root,
            host=host,
            port=port,
            loop=loop,
            flag_registry=flag_registry,
            strict=strict,
            defer_tool_agreement=defer_tool_agreement,
        )
        layout = config.layout
        if config.db_url != layout.default_db_url or layout.store_path.exists():
            return config
        config.refuse_unadopted()
        migrate = migrate_remedy(layout.root)
        raise HostConfigError(
            (
                f"{layout.root} holds no {layout.store_path.relative_to(layout.root)}: run `{migrate}` (or "
                f"`winter-fleet runner init {layout.root}`) to create it",
            )
        )

    def refuse_unadopted(self) -> None:
        """Refuse a directory whose default store is absent while the pre-host ``runner.db`` exists, naming ``migrate``
        — which alone adopts it. A store named by ``db_url``, or a default store that exists, is left alone."""
        layout = self.layout
        if self.db_url != layout.default_db_url or layout.store_path.exists() or not layout.legacy_store_path.exists():
            return
        raise HostConfigError(
            (
                f"{layout.root} holds {layout.legacy_store_path.relative_to(layout.root)} from a runner before "
                f"hosts and no {layout.store_path.relative_to(layout.root)}: run `{migrate_remedy(layout.root)}` "
                f"first to adopt it (see {GRADUATION_PROCEDURE})",
            )
        )

    def reparsed(self, document: Mapping[str, Any]) -> HostConfig:
        """``document`` read as this host's file would be, under this load's overrides, flags and strictness; every
        error is refused as a boot refuses the file's."""
        try:
            return parse(
                dict(document),
                layout=self.layout,
                host=self.host,
                port=self.port,
                loop=self.loop,
                flag_registry=self.flag_registry,
                strict=self.strict,
            )
        except InvalidConfigValue as exc:
            raise HostConfigError((str(exc),)) from exc

    @classmethod
    def graduated(
        cls,
        root: Path,
        legacy: Mapping[str, Any],
        *,
        runner_id: str,
        served: tuple[str, ...],
        flag_registry: FlagRegistry,
        strict: bool,
    ) -> HostConfig:
        """The host a pre-host runner directory at ``root`` graduates to, from its ``blizzard-runner.toml`` as
        ``legacy`` holds it — by graduation's key placement (``GRADUATION_PROCEDURE``): its ``[[runner]]`` takes the
        hub id its store records, ``runner_id``, and binds each project ``served`` when the file names none. Every
        host error is refused."""
        layout = HostLayout(root.resolve())
        return parse(
            graduated_raw(legacy, runner_id=runner_id, served=served),
            layout=layout,
            host=None,
            port=None,
            loop=None,
            flag_registry=flag_registry,
            strict=strict,
        )

    @classmethod
    def scaffold(cls, root: Path, *, hub_url: str | None = None, projects: tuple[str, ...] | None = None) -> HostConfig:
        """The default host for a fresh directory (used by ``init``): one ``[[runner]]`` naming the one
        default ``[[subscription]]``, its projects bound to :data:`_SCAFFOLD_WORKSPACE_ID`,
        which the host serves once the operator declares or creates it. The scaffold declares no ``[[workspace]]``.
        The runner has no ``id`` until it joins."""
        layout = HostLayout(root)
        environ = scaffold_environ()
        entry = scaffold_runner(
            root,
            DEFAULT_RUNNER_NAME,
            subscription=SCAFFOLD_SUBSCRIPTION.slug,
            bindings=tuple(
                ProjectBinding(project, _SCAFFOLD_WORKSPACE_ID)
                for project in (projects if projects is not None else SCAFFOLD_PROJECTS)
            ),
        )
        return cls(
            root=root,
            db_url=layout.default_db_url,
            host=environ.get(ENV_HOST, DEFAULT_HOST),
            port=int(environ.get(ENV_PORT, DEFAULT_PORT)),
            hub_url=hub_url or environ.get(ENV_HUB_URL, DEFAULT_HUB_URL),
            public_urls=PublicOrigins.entries(environ.get(ENV_PUBLIC_URL, "").split(","), ConfigError),
            subscriptions=(SCAFFOLD_SUBSCRIPTION,),
            runners=(entry,),
        )

    def to_toml(self) -> str:
        """The file text: host keys, host tables, then each subscription, workspace, and runner. The store
        URL is omitted when it is the default, as is any value only a hand edit would carry."""
        lines = [
            "# Winter Fleet runner host configuration (winter-fleet runner init)\n",
            f"hub_url = {json.dumps(self.hub_url)}\n",
            f"host = {json.dumps(self.host)}\n",
            f"port = {self.port}\n",
        ]
        if self.tick_seconds is not None:
            lines.append(f"tick_seconds = {self.tick_seconds}\n")
        if self.hub_timeout_seconds != DEFAULT_HUB_TIMEOUT_SECONDS:
            lines.append(f"hub_timeout_seconds = {self.hub_timeout_seconds}\n")
        if self.shutdown_drain_seconds != DEFAULT_SHUTDOWN_DRAIN_SECONDS:
            lines.append(f"shutdown_drain_seconds = {self.shutdown_drain_seconds}\n")
        if self.db_url != self.default_db_url:
            lines.append(f"db_url = {json.dumps(self.db_url)}\n")
        if self.public_urls:
            lines.append(f"public_url = {_toml_origins(self.public_urls)}\n")
        if self.trusted_proxies:
            lines.append(f"trusted_proxies = {json.dumps(list(self.trusted_proxies))}\n")
        lines.append(f"session_secret_env = {json.dumps(self.session_secret_env)}\n")
        if self.host_token.source is TokenSource.HOST_FILE:
            lines.append(f"host_token = {json.dumps(self.host_token.value)}\n")
        lines.extend(self._host_tables())
        for subscription in self.subscriptions:
            lines.append(_subscription_toml(subscription))
        for workspace in self.workspaces:
            lines.append(_workspace_toml(workspace))
        for entry in self.runners:
            lines.append(_runner_toml(entry))
        return "".join(lines)

    def _host_tables(self) -> list[str]:
        lines: list[str] = []
        auth = self.auth
        session_seconds = auth.table.get("session_seconds")
        if (
            auth.superuser
            or auth.hub_role_default != DEFAULT_AUTH_HUB_ROLE
            or auth.users
            or session_seconds is not None
        ):
            lines.append("\n[auth]\n")
            if auth.superuser:
                lines.append(f"superuser = {json.dumps(auth.superuser)}\n")
            lines.append(f"hub_role_default = {json.dumps(auth.hub_role_default)}\n")
            if session_seconds is not None:
                lines.append(f"session_seconds = {_toml_scalar(session_seconds)}\n")
            if auth.users:
                lines.append("\n[auth.users]\n")
                lines.extend(f"{json.dumps(name)} = {json.dumps(role)}\n" for name, role in auth.users)
        lines.extend(self.tracing.to_toml(unit="closed leases"))
        lines.append(_transcripts_toml(self.transcripts))
        if self.worker_stdout.table.body:
            lines.append("\n[worker_stdout]\n")
            lines.extend(f"{key} = {_toml_scalar(value)}\n" for key, value in self.worker_stdout.table.body.items())
        if self.workers.table.body:
            lines.append("\n[workers]\n")
            lines.extend(f"{key} = {_toml_scalar(value)}\n" for key, value in self.workers.table.body.items())
        if self.retention.table.body:
            lines.append("\n[retention]\n")
            lines.extend(f"{key} = {_toml_scalar(value)}\n" for key, value in self.retention.table.body.items())
        if self.worker_scratch_root is not None:
            lines.append(f"\n[worker_scratch]\nroot = {_toml_scalar(self.worker_scratch_root)}\n")
        if self.tools.body:
            lines.append("\n[tools]\n")
            lines.extend(f"{key} = {_toml_scalar(value)}\n" for key, value in self.tools.body.items())
        lines.append(_mark_toml("mark", self.mark))
        return lines


def scaffold_runner(
    root: Path,
    name: str,
    *,
    bindings: tuple[ProjectBinding, ...],
    subscription: str | None = None,
    runner_id: str | None = None,
    agents: int | None = None,
) -> RunnerEntry:
    """A ``[[runner]]`` carrying the scaffold's runner defaults, seeded from the injected ``WR_*`` environment:
    ``init``'s first runner, and each one ``runner add`` appends."""
    environ = scaffold_environ()
    gates = environ.get(ENV_GATES)
    passthrough = environ.get(ENV_ENV_PASSTHROUGH, "")
    own = RunnerConfig(
        root=root,
        db_url=HostLayout(root).default_db_url,
        agents=SCAFFOLD_AGENTS if agents is None else agents,
        gates=tuple(g.strip() for g in gates.split(",") if g.strip()) if gates else (),
        harness_sections=HarnessSections.scaffold(root, environ),
        runner_prompt=environ.get(ENV_RUNNER_PROMPT, ""),
        transcripts_root=environ.get(ENV_TRANSCRIPTS_ROOT, ""),
        worker_env_passthrough=tuple(n.strip() for n in passthrough.split(",") if n.strip()),
    )
    return RunnerEntry(name=name, id=runner_id, subscription=subscription, bindings=bindings, own=own)


def runner_toml(entry: RunnerEntry) -> str:
    """``entry`` as the ``[[runner]]`` table text the host file holds, its sub-tables beneath it."""
    return _runner_toml(entry)


def workspace_toml(workspace: HostWorkspace) -> str:
    """``workspace`` as the ``[[workspace]]`` table text the host file holds, its repos beneath it."""
    return _workspace_toml(workspace)


def subscription_toml(subscription: SubscriptionDeclaration) -> str:
    """``subscription`` as the ``[[subscription]]`` table text the host file holds."""
    return _subscription_toml(subscription)


def _dotenv_text(root: Path) -> str:
    try:
        return (root / ENV_FILENAME).read_text()
    except FileNotFoundError:
        return ""


@collaborator
@dataclass
class _Errors:
    """The errors a read has found so far; :meth:`attempt` runs one step and records its failure."""

    found: list[str] = field(default_factory=list[str])

    def add(self, message: str) -> None:
        self.found.append(message)

    def attempt[T](self, label: str, step: Callable[[], T], fallback: T) -> T:
        try:
            return step()
        except (ConfigError, ValueError, TypeError) as exc:
            self.found.append(f"{label}: {exc}")
            return fallback


def _parse_loop(value: object) -> LoopMode:
    if isinstance(value, str) and value in set(LoopMode):
        return LoopMode(value)
    raise ConfigError(f"loop must be one of {[str(mode) for mode in LoopMode]}, got {value!r}")


def _parse_tick_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ConfigError(f"tick_seconds must be a positive number of seconds, got {value!r}")
    return float(value)


def _parse_wait_seconds(document: ConfigView, key: str, default: float) -> float:
    """``key``'s positive, finite number of seconds, ``default`` when the file states none."""
    if key not in document:
        return default
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{key} must be a positive number of seconds, got {value!r}")
    return float(value)


def parse(
    raw: dict[str, Any],
    *,
    layout: HostLayout,
    host: str | None,
    port: int | None,
    loop: LoopMode | None,
    flag_registry: FlagRegistry,
    strict: bool,
    key_registry: ConfigRegistry | None = None,
    defer_tool_agreement: bool = False,
) -> HostConfig:
    errors = _Errors()
    root = layout.root
    path = layout.config_path
    registry = key_registry or HOST_REGISTRY
    document = ConfigView.root(registry, raw, strict=strict)
    # Resolved first: every key read below that a flag guards reads against it.
    resolved = errors.attempt("[flags]", lambda: resolve_for_keys(document, "runner", flag_registry, ConfigError), None)
    resolution: FlagResolution | None = None
    if resolved is not None:
        document, resolution = resolved
    _refuse_misplaced_keys(document, errors)
    session_secret_env = str(document.get("session_secret_env", DEFAULT_SESSION_SECRET_ENV))
    session_secret = errors.attempt("session_secret_env", lambda: resolve_session_secret(session_secret_env), b"")
    transcripts = Transcripts.of(document.table("transcripts"))
    errors.attempt(
        "[transcripts]", lambda: (transcripts.ship, transcripts.record_max_bytes, transcripts.chunk_max_bytes), None
    )
    worker_stdout = WorkerStdout.of(document.table("worker_stdout"))
    errors.attempt("[worker_stdout]", lambda: worker_stdout.retention_days, 0)
    auth = Auth.of(document.table("auth"))
    errors.attempt("[auth]", lambda: auth.session_seconds, 0)
    workers = Workers.of(document.table("workers"))
    hung_cutoff = errors.attempt(
        "[workers]", lambda: (workers.hung_after_seconds, workers.no_progress_after_seconds), None
    )
    retention = Retention.of(document.table("retention"))
    windows = errors.attempt("[retention]", retention.windows, None)
    if hung_cutoff is not None and windows is not None:
        errors.attempt("[retention]", lambda: refuse_heartbeat_retention_within_hung_cutoff(retention, workers), None)
    scratch_table = document.get("worker_scratch")
    if scratch_table is not None and not isinstance(scratch_table, dict):
        errors.add("[worker_scratch] must be a table")
    scratch = document.table("worker_scratch")
    scratch_root = scratch.get("root")
    if "root" in scratch and (not isinstance(scratch_root, str) or not scratch_root.strip() or "\0" in scratch_root):
        errors.add("worker_scratch.root must be a non-blank string without NUL")
    tools = Table.of(document.table("tools"))
    tools_declared = "tools" in document
    tool_path_prepend = errors.attempt("[tools]", lambda: expanded_path_prepend(tools.names("path_prepend")), ())
    tool_env_passthrough = errors.attempt("[tools]", lambda: tools.names("env_passthrough"), ())
    mark = errors.attempt("[mark]", lambda: _mark(document), MarkSetting())
    subscriptions = errors.attempt("[[subscription]]", lambda: SubscriptionDeclaration.declared(document), ())
    workspaces = _workspaces(document, root=root, errors=errors)
    db_url = str(document.get("db_url")) if "db_url" in document else layout.default_db_url
    if not db_url.strip():
        errors.add("db_url must not be blank")
    resolved_port = errors.attempt(
        "port", lambda: port if port is not None else int(document.get("port", DEFAULT_PORT)), DEFAULT_PORT
    )
    resolved_loop = errors.attempt(
        "loop",
        lambda: loop if loop is not None else _parse_loop(document.get("loop", LoopMode.TIMED.value)),
        LoopMode.TIMED,
    )
    tick_seconds = errors.attempt(
        "tick_seconds",
        lambda: _parse_tick_seconds(document.get("tick_seconds")) if "tick_seconds" in document else None,
        None,
    )
    hub_timeout_seconds = errors.attempt(
        "hub_timeout_seconds",
        lambda: _parse_wait_seconds(document, "hub_timeout_seconds", DEFAULT_HUB_TIMEOUT_SECONDS),
        DEFAULT_HUB_TIMEOUT_SECONDS,
    )
    shutdown_drain_seconds = errors.attempt(
        "shutdown_drain_seconds",
        lambda: _parse_wait_seconds(document, "shutdown_drain_seconds", DEFAULT_SHUTDOWN_DRAIN_SECONDS),
        DEFAULT_SHUTDOWN_DRAIN_SECONDS,
    )
    public_urls = errors.attempt(
        "public_url", lambda: PublicOrigins.entries(document.get("public_url"), ConfigError), ()
    )
    trusted_proxies = errors.attempt(
        "trusted_proxies", lambda: TrustedProxies.entries(document.get("trusted_proxies"), ConfigError), ()
    )
    tracing = errors.attempt(
        "[tracing]", lambda: RunnerTracingConfig.of(document.table("tracing"), ConfigError), RunnerTracingConfig()
    )
    flags: Mapping[str, bool] = {}
    if resolved is not None:
        flags = parse_overrides(document, ConfigError)
    host_token = resolve_token(
        HOST_TOKEN_VARIABLE,
        environ=os.environ,
        from_file=str(document.get("host_token", "")),
        dotenv_text=_dotenv_text(root),
    )
    entries = _runner_entries(document, root=root, db_url=db_url, path=path, errors=errors)
    _check_runner_uniqueness(entries, has_host_token=bool(host_token.value), errors=errors)
    tool_profile_conflict: str | None = None
    if not tools_declared:
        agreement = _Errors()
        tool_path_prepend, tool_env_passthrough = _agreed_tool_profile(entries, errors=agreement)
        if agreement.found and defer_tool_agreement:
            tool_profile_conflict = agreement.found[0]
        else:
            errors.found.extend(agreement.found)
    if errors.found:
        raise HostConfigError(tuple(errors.found))
    held = held_keys(registry, raw, resolution.flags) if resolution is not None else ()
    return HostConfig(
        root=root,
        db_url=db_url,
        host=host or str(document.get("host", DEFAULT_HOST)),
        port=resolved_port,
        loop=resolved_loop,
        tick_seconds=tick_seconds,
        hub_timeout_seconds=hub_timeout_seconds,
        shutdown_drain_seconds=shutdown_drain_seconds,
        hub_url=str(document.get("hub_url", DEFAULT_HUB_URL)),
        public_urls=public_urls,
        trusted_proxies=trusted_proxies,
        session_secret_env=session_secret_env,
        session_secret=session_secret,
        auth=auth,
        tracing=tracing,
        flags=flags,
        flag_resolution=resolution,
        held_keys=held,
        flag_registry=flag_registry,
        strict=strict,
        transcripts=transcripts,
        worker_stdout=worker_stdout,
        workers=workers,
        retention=retention,
        worker_scratch_root=scratch_root,
        tools=tools,
        tool_path_prepend=tool_path_prepend,
        tool_env_passthrough=tool_env_passthrough,
        host_token=host_token,
        mark=mark,
        subscriptions=subscriptions,
        workspaces=workspaces,
        runners=entries,
        warnings=(
            *_permission_warnings(path, holds_credentials="host_token" in document),
            *(f"{entry.key} is ignored while the flag {entry.flag} is off" for entry in held),
        ),
        tool_profile_conflict=tool_profile_conflict,
        authored=raw,
    )


#: The agent count a flat runner file declaring no ``max_agents`` ran with.
_LEGACY_MAX_AGENTS = 1
#: The workspace a flat runner file graduates into when it set no ``workspace_id`` — the one it always named.
_GRADUATED_WORKSPACE_ID = "workspace-local"


def read_legacy_document(layout: HostLayout) -> dict[str, Any]:
    """The pre-host ``blizzard-runner.toml`` of the runner directory ``layout`` names, decoded — the document
    :meth:`HostConfig.graduated` takes. :class:`ConfigError` when it cannot be read or is not TOML."""
    path = layout.legacy_config_path
    try:
        text = path.read_text()
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    return decode_host_text(text, what=str(path))


def graduated_raw(legacy: Mapping[str, Any], *, runner_id: str, served: tuple[str, ...]) -> dict[str, Any]:
    """The host file a flat runner file graduates to, as parsed TOML: the host keys at the top, its ``workspace_*``
    and prompt keys as one ``[[workspace]]``, and everything else as one ``[[runner]]``."""
    raw: dict[str, Any] = {key: legacy[key] for key in _GRADUATED_HOST_KEYS if key in legacy}
    workspace = {home: legacy[key] for key, home in GRADUATED_WORKSPACE_KEYS.items() if key in legacy}
    workspace.setdefault("id", _GRADUATED_WORKSPACE_ID)
    runner: dict[str, Any] = {key: value for key, value in legacy.items() if key not in _LEGACY_KEYS}
    runner["id"] = runner_id
    runner["name"] = legacy.get("name", legacy.get("runner_id", DEFAULT_RUNNER_NAME))
    runner["agents"] = legacy.get("max_agents", _LEGACY_MAX_AGENTS)
    projects = legacy["projects"] if "projects" in legacy else list(served)
    runner["projects"] = [{"project": project, "workspace": workspace["id"]} for project in projects]
    declared = legacy.get("subscription")
    if declared is None:
        usage = legacy.get("external_subscription_usage", {})
        synthesized = {
            "slug": SCAFFOLD_SUBSCRIPTION.slug,
            "name": SCAFFOLD_SUBSCRIPTION.name,
            "provider": SCAFFOLD_SUBSCRIPTION.provider,
            **{key: usage[key] for key in ("credentials_path", "sample_interval_seconds") if key in usage},
        }
        raw["subscription"] = [synthesized]
        runner["subscription"] = SCAFFOLD_SUBSCRIPTION.slug
    elif (
        (declared_list := as_list(declared)) is not None
        and len(declared_list) == 1
        and (sole := as_table(declared_list[0])) is not None
    ):
        runner["subscription"] = sole.get("slug")
    elif declared_list:
        # Which plan the runner spends is the one its enabled harness spends — a choice no key records.
        raise ConfigError(
            f"the runner file declares {len(declared_list)} [[subscription]]s, and which one the runner spends is not "
            f"recorded: graduate it by hand ({GRADUATION_PROCEDURE})"
        )
    raw["workspace"] = [workspace]
    raw["runner"] = [runner]
    return raw


def _refuse_misplaced_keys(raw: ConfigView, errors: _Errors) -> None:
    """Top-level keys with no home under a host, and keys whose home is a ``[[runner]]`` or
    ``[[workspace]]``, each named with where it belongs."""
    for key, home in RETIRED_KEYS.items():
        if key in raw:
            errors.add(f"{key!r} has no home under a host: it is {home}")
    for key in RUNNER_HOME_KEYS:
        if key in raw:
            errors.add(f"{key!r} belongs under [[runner]], not at the top level")
    for key in _WORKSPACE_HOME_KEYS:
        if key in raw:
            errors.add(f"{key!r} belongs under [[workspace]], not at the top level")


def _entries(document: ConfigView, table: str, errors: _Errors) -> list[ConfigView]:
    raw = as_list(document.get(table, []))
    if raw is None:
        errors.add(f"[[{table}]] must be an array of tables")
        return []
    entries: list[ConfigView] = []
    for position, entry in enumerate(raw, start=1):
        if as_table(entry) is not None:
            entries.append(document.element(table, entry))
        else:
            errors.add(f"[[{table}]] #{position} must be a table")
    return entries


class _ValidationChildren:
    """Provider configuration validation never starts a child."""

    def run(self, *args: object, **kwargs: object) -> Never:
        raise AssertionError("workspace validation cannot launch a child")

    spawn = run
    spawn_pty = run
    run_foreground = run


def _workspaces(document: ConfigView, *, root: Path, errors: _Errors) -> tuple[HostWorkspace, ...]:
    from winter_fleet.runner.process.child_env import ChildEnv

    launch = WorkspaceLaunch(children=_ValidationChildren(), env=ChildEnv(()))
    workspaces: list[HostWorkspace] = []
    for position, entry in enumerate(_entries(document, "workspace", errors), start=1):
        label = (
            f"[[workspace]] {entry.get('id')!r}" if isinstance(entry.get("id"), str) else f"[[workspace]] #{position}"
        )
        workspace = errors.attempt(label, lambda entry=entry: _workspace(entry), None)
        if workspace is None:
            continue
        try:
            build_workspace_provider(workspace.settings(root), launch=launch)
        except ValueError as exc:
            errors.add(f"{label}: {exc}")
            continue
        if any(other.id == workspace.id for other in workspaces):
            errors.add(f"{label}: duplicate [[workspace]] id {workspace.id!r}")
            continue
        resolved = workspace.settings(root).effective_workspace_root
        for other in workspaces:
            if other.settings(root).effective_workspace_root != resolved:
                continue
            shared = sorted(set(other.envs) & set(workspace.envs))
            if workspace.provider == other.provider == "basic":
                # A basic pool owns its root's managed directories outright, so a second one there evicts the first's.
                errors.add(f"{label}: is a basic workspace on root {resolved!r}, as is workspace {other.id!r}")
            elif shared:
                errors.add(
                    f"{label}: shares root {resolved!r} with workspace {other.id!r} "
                    f"and both name environment(s) {', '.join(shared)}"
                )
        workspaces.append(workspace)
    return tuple(workspaces)


def record_prompt(record: HostRecord, host_root: Path) -> EffectiveWorkspacePrompt:
    """The prompt workspace ``record``'s settings resolve to, a relative ``prompt_file`` against ``host_root``;
    raises :class:`ConfigError` for a file or packaged sample that is not there."""
    workspace = HostWorkspace(
        id=record.key,
        prompt=str(record.settings.get("prompt", "")),
        prompt_file=str(record.settings.get("prompt_file", "")),
        prompt_package=str(record.settings.get("prompt_package", "")),
    )
    origin = workspace.prompt_source()
    return EffectiveWorkspacePrompt(
        prompt=workspace.resolved_prompt(host_root),
        source="default" if origin == "none" else "config",
        origin=origin,
    )


def _workspace(entry: ConfigView) -> HostWorkspace:
    identity = entry.get("id")
    if not isinstance(identity, str) or not identity.strip():
        raise ConfigError("id must be a non-blank string")
    provider = entry.get("provider", "winter")
    if provider not in WORKSPACE_PROVIDERS:
        names = " or ".join(repr(name) for name in WORKSPACE_PROVIDERS)
        raise ConfigError(f"provider must be {names}, got {provider!r}")
    cap = entry.get("max_environments", DEFAULT_MAX_ENVIRONMENTS)
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        raise ConfigError(f"max_environments must be a positive integer, got {cap!r}")
    git_timeout = _parse_call_timeout(entry, "git_timeout_seconds", 0.0) if "git_timeout_seconds" in entry else None
    winter_timeout = _parse_call_timeout(entry, "winter_timeout_seconds", DEFAULT_WINTER_TIMEOUT_SECONDS)
    envs = entry.get("envs", DEFAULT_ENV_POOL)
    if not isinstance(envs, (list, tuple)):
        raise ConfigError(f"envs must be a list of environment names, got {envs!r}")
    return HostWorkspace(
        id=identity.strip(),
        root=str(entry.get("root", "")),
        provider=provider,
        envs=tuple(str(env) for env in cast(Sequence[object], envs)),
        max_environments=cap,
        repos=workspace_repos(entry),
        base_branch=str(entry.get("base_branch", DEFAULT_BASE_BRANCH)),
        prompt=str(entry.get("prompt", "")),
        prompt_file=str(entry.get("prompt_file", "")),
        prompt_package=str(entry.get("prompt_package", "")),
        git_timeout_seconds=git_timeout,
        winter_timeout_seconds=winter_timeout,
    )


def _parse_call_timeout(entry: ConfigView, key: str, default: float) -> float:
    """A child process's timeout: :func:`_parse_wait_seconds`, within what the subprocess poll can wait."""
    seconds = _parse_wait_seconds(entry, key, default)
    if seconds > _MAX_CHECK_SECONDS:
        raise ConfigError(f"{key} must be at most {_MAX_CHECK_SECONDS} seconds, got {entry.get(key)!r}")
    return seconds


def _runner_entries(
    document: ConfigView, *, root: Path, db_url: str, path: Path, errors: _Errors
) -> tuple[RunnerEntry, ...]:
    entries: list[RunnerEntry] = []
    for position, entry in enumerate(_entries(document, "runner", errors), start=1):
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.add(f"[[runner]] #{position} has no name")
            continue
        entries.append(parse_runner_entry(entry, name.strip(), root=root, db_url=db_url, path=path))
    return tuple(entries)


def parse_runner_entry(raw: ConfigView, name: str, *, root: Path, db_url: str, path: Path) -> RunnerEntry:
    problems = _Errors()
    identity = raw.get("id")
    if "id" in raw and (not isinstance(identity, str) or not identity.strip()):
        problems.add(f"id must be a non-blank string, got {identity!r}")
        identity = None
    subscription = raw.get("subscription")
    if subscription is not None and not isinstance(subscription, str):
        problems.add(f"subscription must name a [[subscription]] slug, got {subscription!r}")
        subscription = None
    for key, home in _RUNNER_RETIRED_KEYS.items():
        if key in raw:
            problems.add(f"{key!r} has no home under a host: it is {home}")
    bindings = _bindings(raw, problems)
    agents = _runner_agents(raw, bindings, problems)
    own = problems.attempt(
        "its tables",
        lambda: replace(_own_tables(raw, root=root, db_url=db_url, path=path), agents=agents),
        None,
    )
    return RunnerEntry(
        name=name,
        id=identity.strip() if isinstance(identity, str) else None,
        subscription=subscription,
        bindings=bindings,
        own=own,
        errors=tuple(problems.found),
        authored=raw,
    )


def _runner_agents(raw: ConfigView, bindings: tuple[ProjectBinding, ...], errors: _Errors) -> int:
    """The runner's one agent count: its own ``agents``, an error when a runner with bindings sets none."""
    if "agents" in raw:
        agents = raw.get("agents")
        if isinstance(agents, bool) or not isinstance(agents, int) or agents < 1:
            errors.add(f"agents must be a positive integer, got {agents!r}")
            return 0
        return agents
    if bindings:
        errors.add("has no agents: set `agents` on the runner")
    return 0


def _bindings(raw: ConfigView, errors: _Errors) -> tuple[ProjectBinding, ...]:
    if "projects" not in raw:
        errors.add("has no projects: list the projects it serves, or `projects = []` to serve none")
        return ()
    listed_value = raw.get("projects")
    listed = as_list(listed_value)
    if listed is None:
        errors.add(f"projects must be a list of {{ project, workspace }} bindings, got {listed_value!r}")
        return ()
    bindings: list[ProjectBinding] = []
    for binding in listed:
        entry = raw.element("projects", binding)
        project = entry.get("project") if isinstance(binding, dict) else None
        workspace = entry.get("workspace") if isinstance(binding, dict) else None
        if (
            not isinstance(project, str)
            or not project.strip()
            or not isinstance(workspace, str)
            or not workspace.strip()
        ):
            errors.add(f"projects entry {binding!r} must name a project and a workspace")
            continue
        label = f"binding of project {project.strip()!r}"
        if isinstance(binding, dict) and entry.get("agents") is not None:
            errors.add(f"{label}: `agents` has no home on a binding: it is `[[runner]] agents`")
            continue
        if any(bound.project == project.strip() for bound in bindings):
            errors.add(f"{label}: project {project.strip()!r} is bound more than once")
            continue
        bindings.append(ProjectBinding(project.strip(), workspace.strip()))
    return tuple(bindings)


# Lease stamps fit signed INTEGER. The subprocess poll timeout must fit that range in milliseconds.
_MAX_LEASE_INTEGER = 2**31 - 1
_MAX_CHECK_SECONDS = _MAX_LEASE_INTEGER // 1000


def _positive_integer(table: ConfigView, key: str, default: int, *, path: str) -> int:
    """``key`` of ``table`` as a whole number from 1 to :data:`_MAX_LEASE_INTEGER`, or ``default`` when absent."""
    value = table.get(key, default)
    if type(value) is not int or not 1 <= value <= _MAX_LEASE_INTEGER:
        raise ConfigError(f"{path} must be an integer from 1 to {_MAX_LEASE_INTEGER}, got {value!r}")
    return value


def _positive_number(table: ConfigView, key: str, default: float, *, path: str) -> float:
    """``key`` of ``table`` as a finite number above zero, or ``default`` when absent."""
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
        raise ConfigError(f"{path} must be a positive number, got {value!r}")
    return float(value)


def _own_tables(raw: ConfigView, *, root: Path, db_url: str, path: Path) -> RunnerConfig:
    """The tables only a runner owns, parsed onto a :class:`RunnerConfig` the host's keys are projected over."""
    sections = HarnessSections.parse(raw, root=root, path=path)
    harness = Table.of(raw.table("harness"))
    declared_gates = raw.get("gates", [])
    gates = as_list(declared_gates)
    if gates is None:
        raise ConfigError(f"gates must be a list of node names, got {declared_gates!r}")
    spend = Spend.of(raw.table("cost"))
    throttle = Throttle.of(raw.table("throttle"))
    context = Context.of(raw.table("context"))
    worker = Table.of(raw.table("worker"))
    judgement = raw.table("judgement")
    defaults = raw.table("node_defaults")
    retries = defaults.get("retries_max", RunnerNodeDefaults.retries_max)
    timeout = defaults.get("checks_timeout_seconds", RunnerNodeDefaults.checks_timeout_seconds)
    if type(retries) is not int or not 0 <= retries <= _MAX_LEASE_INTEGER:
        raise ConfigError(
            f"node_defaults.retries_max must be an integer from 0 to {_MAX_LEASE_INTEGER}, got {retries!r}"
        )
    if type(timeout) is not int or not 1 <= timeout <= _MAX_CHECK_SECONDS:
        raise ConfigError(
            f"node_defaults.checks_timeout_seconds must be an integer from 1 to {_MAX_CHECK_SECONDS}, got {timeout!r}"
        )
    limit = defaults.get("time_limit_seconds", RunnerNodeDefaults.time_limit_seconds)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= _MAX_LEASE_INTEGER):
        raise ConfigError(
            f"node_defaults.time_limit_seconds must be an integer from 1 to {_MAX_LEASE_INTEGER}, got {limit!r}"
        )
    nudges = defaults.get("nudges", RunnerNodeDefaults.nudges)
    if type(nudges) is not int or not 0 <= nudges <= _MAX_LEASE_INTEGER:
        raise ConfigError(f"node_defaults.nudges must be an integer from 0 to {_MAX_LEASE_INTEGER}, got {nudges!r}")
    overload = raw.table("overload")
    backoff_base = _positive_integer(
        overload, "backoff_base_seconds", DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS, path="overload.backoff_base_seconds"
    )
    backoff_cap = _positive_integer(
        overload, "backoff_cap_seconds", DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS, path="overload.backoff_cap_seconds"
    )
    if backoff_cap < backoff_base:
        raise ConfigError(
            f"overload.backoff_cap_seconds {backoff_cap} is below overload.backoff_base_seconds {backoff_base}"
        )
    mark = _mark(raw)
    return RunnerConfig(
        root=root,
        db_url=db_url,
        harness_sections=sections,
        autonomy=parse_autonomy(harness.get("autonomy"), path),
        autonomy_source=effective_autonomy_source(sections, "autonomy" in harness.view),
        harness_config_dir=parse_harness_config_dir(harness.get("config_dir"), root, path),
        harness_identity_timeout_seconds=_positive_number(
            harness.view,
            "identity_timeout_seconds",
            declared_identity_timeout_seconds(),
            path="harness.identity_timeout_seconds",
        ),
        gates=tuple(str(gate) for gate in gates),
        runner_prompt=str(raw.get("runner_prompt", "")),
        runner_prompt_file=str(raw.get("runner_prompt_file", "")),
        mark_emoji=mark.emoji,
        mark_icon_file=mark.icon_file,
        transcripts_root=str(raw.get("transcripts_root", "")),
        queue_strict=Queue.of(raw.table("queue")).strict,
        chunk_cap_usd=spend.chunk_cap_usd,
        runner_ceiling_usd=spend.ceiling_usd,
        runner_ceiling_window_hours=spend.window_hours,
        throttle=throttle.settings(ceiling_usd=spend.ceiling_usd, ceiling_window_hours=spend.window_hours),
        context_warn_tokens=context.warn_tokens,
        context_sample_interval_seconds=context.sample_interval_seconds,
        judgement_verdict_stale_after_seconds=_positive_integer(
            judgement,
            "verdict_stale_after_seconds",
            DEFAULT_VERDICT_STALE_AFTER_SECONDS,
            path="judgement.verdict_stale_after_seconds",
        ),
        judgement_check_output_chars=_positive_integer(
            judgement, "check_output_chars", DEFAULT_CHECK_OUTPUT_CHARS, path="judgement.check_output_chars"
        ),
        overload_backoff_base_seconds=backoff_base,
        overload_backoff_cap_seconds=backoff_cap,
        overload_attempts=_positive_integer(overload, "attempts", DEFAULT_OVERLOAD_ATTEMPTS, path="overload.attempts"),
        worker_env_passthrough=worker.names("env_passthrough"),
        worker_path_prepend=expanded_path_prepend(worker.names("path_prepend")),
        node_defaults=RunnerNodeDefaults(retries, timeout, limit, nudges),
        worker_shell=parsed_worker_shell(worker.get("shell")),
        worker_env_values=_worker_env_values(worker),
        worker_env_file=_worker_env_file(worker.get("env_file")),
    )


def _mark(document: ConfigView) -> MarkSetting:
    """The ``mark`` table of a host or a ``[[runner]]``. The image file is not read here: one gone missing since it was
    set refuses nothing."""
    table = document.table("mark")
    emoji: str | None = None
    if "emoji" in table:
        try:
            emoji = parse_emoji(table.get("emoji"))
        except MarkRefused as exc:
            raise ConfigError(f"mark.emoji {exc.message}") from exc
    icon_file = table.get("icon_file")
    if "icon_file" in table and (not isinstance(icon_file, str) or not icon_file.strip() or "\0" in icon_file):
        raise ConfigError("mark.icon_file must be a non-blank path without NUL")
    try:
        require_one_mark(emoji, icon_file)
    except MarkConflict as exc:
        raise ConfigError(f"mark.emoji and mark.icon_file are both set: {exc.message}") from exc
    return MarkSetting(emoji, icon_file)


def _mark_toml(table: str, mark: MarkSetting) -> str:
    """``mark`` as ``[table]``; empty for none."""
    if mark.emoji is not None:
        return f"\n[{table}]\nemoji = {json.dumps(mark.emoji, ensure_ascii=False)}\n"
    if mark.icon_file is not None:
        return f"\n[{table}]\nicon_file = {json.dumps(mark.icon_file)}\n"
    return ""


def _worker_env_values(worker: Table) -> tuple[tuple[str, str], ...]:
    """``[worker] env``: string values under environment names, none a name the runner writes itself."""
    declared = worker.get("env")
    if declared is None:
        return ()
    table = as_table(declared)
    if table is None:
        raise ConfigError(f"worker.env must be a table of names to string values, got {declared!r}")
    values: list[tuple[str, str]] = []
    for name, value in table.items():
        if not is_env_name(name):
            raise ConfigError(f"worker.env name {name!r} is not an environment variable name")
        if reason := worker_env_refusal(name):
            raise ConfigError(f"worker.env {name} {reason}")
        if not isinstance(value, str):
            raise ConfigError(f"worker.env {name} must be a string, got {value!r}")
        values.append((name, value))
    return tuple(values)


def _worker_env_file(declared: object) -> str | None:
    """``[worker] env_file``: an absolute path, read at each worker launch rather than here."""
    if declared is None or declared == "":
        return None
    if not isinstance(declared, str) or not Path(declared).is_absolute():
        raise ConfigError(f"worker.env_file must be an absolute path, got {declared!r}")
    return declared


def _check_runner_uniqueness(entries: tuple[RunnerEntry, ...], *, has_host_token: bool, errors: _Errors) -> None:
    """The host errors only the whole set of runners shows: a repeated id or name, and more
    than one runner on a host with no host token."""
    errors.found.extend(f"two [[runner]] entries share the {kind} {key!r}" for kind, key in _repeats(entries))
    if len(entries) > 1 and not has_host_token:
        errors.add(f"more than one [[runner]] needs a host token ({HOST_TOKEN_VARIABLE}), and none is set")


def _agreed_tool_profile(
    entries: tuple[RunnerEntry, ...], *, errors: _Errors
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The tool profile a host with no ``[tools]`` table resolves to: the runners' ``[worker] path_prepend`` and
    ``env_passthrough`` when every runner that parsed agrees on them, else an error naming ``[tools]``. A host with no
    runner has an empty profile."""
    profiles = {(own.worker_path_prepend, own.worker_env_passthrough) for entry in entries if (own := entry.own)}
    if len(profiles) > 1:
        errors.add(
            "the [[runner]] entries disagree on [runner.worker] path_prepend or env_passthrough, which the host's "
            "own tool children also run under; declare the host's profile in a [tools] table"
        )
    return next(iter(profiles)) if len(profiles) == 1 else ((), ())


def _repeats(entries: tuple[RunnerEntry, ...]) -> list[tuple[str, str]]:
    """Each ``(kind, key)`` two entries share, over the keys that decide whether runners clash."""
    repeats: list[tuple[str, str]] = []
    for kind, keys in (
        ("id", [entry.id for entry in entries]),
        ("name", [entry.name for entry in entries]),
    ):
        repeats.extend((kind, key) for key in sorted({key for key in keys if key is not None and keys.count(key) > 1}))
    return repeats


def _permission_warnings(path: Path, *, holds_credentials: bool) -> tuple[str, ...]:
    if not holds_credentials or not path.exists() or not path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH):
        return ()
    return (f"{path} holds credentials and is readable by others; restrict it to its owner (chmod 600)",)


def _transcripts_toml(transcripts: Transcripts) -> str:
    """The ``[transcripts]`` table: the lane's switch, then each byte ceiling live once overridden and commented at
    its default otherwise, so the scaffolded file shows an operator what each ceiling is and how the two order."""
    caps = "".join(
        f"{key} = {value}\n" if value is not None else f"# {key} = {default}\n"
        for key, value, default in (
            ("record_max_bytes", transcripts.record_max_bytes, TRANSCRIPT_RECORD_MAX_BYTES),
            ("chunk_max_bytes", transcripts.chunk_max_bytes, CHUNK_TRANSCRIPT_MAX_BYTES),
        )
    )
    return (
        "\n# The transcript outbound lane — off by default; the hub's own\n"
        "# durable, compressed-at-rest segment store is already landed, so\n"
        "# turning this on is a rollout decision, not a bandwidth-for-nothing one.\n"
        "[transcripts]\n"
        f"ship = {'true' if transcripts.ship else 'false'}\n"
        "# This lane's own byte ceilings, shown at their defaults;\n"
        "# uncomment to override. Widen `chunk_max_bytes` for a backfill window — a\n"
        "# `winter-fleet runner transcript reship` spends that budget a SECOND time over the\n"
        "# same chunk — then restore it. Keep `record_max_bytes` at or BELOW the hub's own\n"
        "# `record_max_bytes`: over the hub's, a record loses its turns whole; over this\n"
        "# one, the pump merely shrinks them.\n" + caps
    )


def _toml_origins(origins: tuple[str, ...]) -> str:
    return json.dumps(origins[0]) if len(origins) == 1 else json.dumps(list(origins))


def _toml_scalar(value: object) -> str:
    return json.dumps(value) if not isinstance(value, bool) else str(value).lower()


def _subscription_toml(subscription: SubscriptionDeclaration) -> str:
    return (
        "\n[[subscription]]\n"
        f"slug = {json.dumps(subscription.slug)}\n"
        f"name = {json.dumps(subscription.name)}\n"
        f"provider = {json.dumps(subscription.provider)}\n"
        f"sample_interval_seconds = {subscription.sample_interval_seconds}\n"
        f"unconfirmed_grace_seconds = {subscription.unconfirmed_grace_seconds}\n"
        f"assumed_reset_seconds = {subscription.assumed_reset_seconds}\n"
        + (
            f"credentials_path = {json.dumps(subscription.credentials_path)}\n"
            if subscription.credentials_path is not None
            else ""
        )
        + (
            f"usage_api_base = {json.dumps(subscription.usage_api_base)}\n"
            if subscription.usage_api_base is not None
            else ""
        )
    )


def _workspace_toml(workspace: HostWorkspace) -> str:
    return (
        "\n[[workspace]]\n"
        f"id = {json.dumps(workspace.id)}\n"
        f"root = {json.dumps(workspace.root)}\n"
        f"provider = {json.dumps(workspace.provider)}\n"
        f"envs = {json.dumps(list(workspace.envs))}\n"
        f"max_environments = {workspace.max_environments}\n"
        f"base_branch = {json.dumps(workspace.base_branch)}\n"
        f"prompt = {json.dumps(workspace.prompt)}\n"
        f"prompt_file = {json.dumps(workspace.prompt_file)}\n"
        f"prompt_package = {json.dumps(workspace.prompt_package)}\n"
        + _workspace_timeouts_toml(workspace)
        + "".join(
            f"\n[[workspace.repo]]\nname = {json.dumps(repo.name)}\nurl = {json.dumps(repo.url)}\n"
            for repo in workspace.repos
        )
    )


def _workspace_timeouts_toml(workspace: HostWorkspace) -> str:
    """The timeouts ``workspace`` sets away from their defaults, which an unset key leaves to the provider."""
    lines = ""
    if workspace.git_timeout_seconds is not None:
        lines += f"git_timeout_seconds = {workspace.git_timeout_seconds}\n"
    if workspace.winter_timeout_seconds != DEFAULT_WINTER_TIMEOUT_SECONDS:
        lines += f"winter_timeout_seconds = {workspace.winter_timeout_seconds}\n"
    return lines


_TABLE_HEADER = re.compile(r"^\[([^\[\]]+)\]$", re.MULTILINE)


def _runner_toml(entry: RunnerEntry) -> str:
    own = entry.own
    projects = ", ".join(
        f"{{ project = {json.dumps(b.project)}, workspace = {json.dumps(b.workspace)} }}" for b in entry.bindings
    )
    text = "\n[[runner]]\n"
    if entry.id is not None:
        text += f"id = {json.dumps(entry.id)}\n"
    text += f"name = {json.dumps(entry.name)}\n"
    if entry.subscription is not None:
        text += f"subscription = {json.dumps(entry.subscription)}\n"
    if own is not None and own.agents:
        text += f"agents = {own.agents}\n"
    text += f"projects = [{projects}]\n"
    if own is None:
        return text
    text += f"gates = {json.dumps(list(own.gates))}\n"
    text += f"runner_prompt = {json.dumps(own.runner_prompt)}\n"
    text += f"runner_prompt_file = {json.dumps(own.runner_prompt_file)}\n"
    text += f"transcripts_root = {json.dumps(own.transcripts_root)}\n"
    text += "".join(section.root_toml() for section in own.harness_sections)
    text += _mark_toml("runner.mark", MarkSetting(own.mark_emoji, own.mark_icon_file))
    text += f"\n[runner.harness]\nautonomy = {json.dumps(str(own.autonomy))}\n"
    if own.harness_config_dir:
        text += f"config_dir = {json.dumps(str(own.harness_config_dir))}\n"
    if own.harness_identity_timeout_seconds != declared_identity_timeout_seconds():
        text += f"identity_timeout_seconds = {own.harness_identity_timeout_seconds}\n"
    text += _under_runner("".join(section.table_toml() for section in own.harness_sections))
    text += (
        "\n[runner.worker]\n"
        f"env_passthrough = {json.dumps(list(own.worker_env_passthrough))}\n"
        f"path_prepend = {json.dumps(list(own.worker_path_prepend))}\n"
        f"shell = {json.dumps(own.worker_shell)}\n"
    )
    if own.worker_env_file:
        text += f"env_file = {json.dumps(own.worker_env_file)}\n"
    if own.worker_env_values:
        text += "\n[runner.worker.env]\n" + "".join(
            f"{name} = {json.dumps(value)}\n" for name, value in own.worker_env_values
        )
    if own.node_defaults != RunnerNodeDefaults():
        text += (
            "\n[runner.node_defaults]\n"
            f"retries_max = {own.node_defaults.retries_max}\n"
            f"checks_timeout_seconds = {own.node_defaults.checks_timeout_seconds}\n"
            f"nudges = {own.node_defaults.nudges}\n"
        )
        if own.node_defaults.time_limit_seconds is not None:
            text += f"time_limit_seconds = {own.node_defaults.time_limit_seconds}\n"
    if own.queue_strict:
        text += "\n[runner.queue]\nstrict = true\n"
    spend = [
        f"{key} = {value}\n"
        for key, value in (("chunk_cap_usd", own.chunk_cap_usd), ("runner_ceiling_usd", own.runner_ceiling_usd))
        if value is not None
    ]
    if spend:
        text += "\n[runner.cost]\n" + "".join(spend) + f"window_hours = {own.runner_ceiling_window_hours}\n"
    text += throttle_toml(own.throttle)
    if own.context_warn_tokens is not None:
        text += (
            "\n[runner.context]\n"
            f"warn_tokens = {own.context_warn_tokens}\n"
            f"sample_interval_seconds = {own.context_sample_interval_seconds}\n"
        )
    if (own.judgement_verdict_stale_after_seconds, own.judgement_check_output_chars) != (
        DEFAULT_VERDICT_STALE_AFTER_SECONDS,
        DEFAULT_CHECK_OUTPUT_CHARS,
    ):
        text += (
            "\n[runner.judgement]\n"
            f"verdict_stale_after_seconds = {own.judgement_verdict_stale_after_seconds}\n"
            f"check_output_chars = {own.judgement_check_output_chars}\n"
        )
    text += _overload_toml(own)
    return text


def _overload_toml(own: RunnerConfig) -> str:
    """``[runner.overload]``, holding only the keys set away from their defaults."""
    lines = "".join(
        f"{key} = {value}\n"
        for key, value, default in (
            ("backoff_base_seconds", own.overload_backoff_base_seconds, DEFAULT_OVERLOAD_BACKOFF_BASE_SECONDS),
            ("backoff_cap_seconds", own.overload_backoff_cap_seconds, DEFAULT_OVERLOAD_BACKOFF_CAP_SECONDS),
            ("attempts", own.overload_attempts, DEFAULT_OVERLOAD_ATTEMPTS),
        )
        if value != default
    )
    return f"\n[runner.overload]\n{lines}" if lines else ""


def throttle_toml(settings: ThrottleSettings | None) -> str:
    """``[runner.throttle]``, each hold-or-release choice that is not ``hold``, and each configured lever's sub-table,
    and only those; loading the text gives back ``settings``."""
    if settings is None:
        return ""
    text = "\n[runner.throttle]\n"
    for key, choice in (("on_decline", settings.on_decline), ("on_usage_limit", settings.on_usage_limit)):
        if choice is not HoldOrRelease.HOLD:
            text += f"{key} = {json.dumps(choice.value)}\n"
    if (pace := settings.pace) is not None:
        text += "\n[runner.throttle.pace]\n"
        if pace.window is not None:
            text += f"window = {json.dumps(pace.window)}\n"
        text += f"lead_pct = {json.dumps(pace.lead_pct)}\n"
        for step in pace.taper:
            text += (
                "\n[[runner.throttle.pace.taper]]\n"
                f"from_pct = {json.dumps(step.from_pct)}\nlead_pct = {json.dumps(step.lead_pct)}\n"
            )
    if (utilization := settings.utilization) is not None:
        text += f"\n[runner.throttle.utilization]\nbelow_pct = {json.dumps(utilization.below_pct)}\n"
        if utilization.windows is not None:
            text += f"windows = {json.dumps(list(utilization.windows))}\n"
    if (budget := settings.budget) is not None:
        text += (
            f"\n[runner.throttle.budget]\nusd = {json.dumps(budget.usd)}\n"
            f"window_hours = {json.dumps(budget.window_hours)}\n"
        )
    if (schedule := settings.schedule) is not None:
        days = [DAY_NAMES[day] for day in schedule.days]
        spans = [f"{_clock(span.start_minute)}-{_clock(span.end_minute)}" for span in schedule.spans]
        text += f"\n[runner.throttle.schedule]\ndays = {json.dumps(days)}\n"
        if spans:
            text += f"hours = {json.dumps(spans)}\n"
    return text


def _clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _under_runner(tables: str) -> str:
    """The harness sections' file-level tables, rehomed beneath ``[[runner]]``."""
    return _TABLE_HEADER.sub(r"[runner.\1]", tables)


def bindings_for(
    declared: Sequence[str], projects: tuple[str, ...], workspaces: tuple[str, ...]
) -> tuple[ProjectBinding, ...]:
    """One binding per project of ``projects``, each to its workspace. Raises :class:`HostConfigError` when a
    workspace of ``workspaces`` is not one of the ``declared`` workspace ids, or when they are given neither once nor
    once per project — and, with none given, when the host does not declare exactly one."""
    if not workspaces:
        if len(declared) != 1:
            raise HostConfigError(
                (
                    f"this host declares {len(declared)} workspaces ({', '.join(declared) or 'none'}); name the "
                    "one each --project runs in with --workspace",
                )
            )
        workspaces = (declared[0],)
    for workspace in workspaces:
        if workspace not in declared:
            raise HostConfigError(
                (f"--workspace {workspace!r} is not a workspace this host declares ({', '.join(declared)})",)
            )
    if len(workspaces) != 1 and len(workspaces) != len(projects):
        raise HostConfigError((f"give --workspace once, or once per --project ({len(projects)})",))
    return tuple(
        ProjectBinding(project, workspaces[0] if len(workspaces) == 1 else workspaces[index])
        for index, project in enumerate(projects)
    )
