"""The runner-spawned-child environment allowlist (``bzh:worker-env-allowlist``).

The one builder every runner-launched child's env comes from: the **tool profile** for the runner's own tools, the
**worker profile** for worker, judge and resume spawns, which add the per-spawn identity. Never a full ``os.environ``
copy: anything not named here — foremost a daemon credential — is absent from every child by construction."""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.setting_names import HUB_TOKEN_PREFIX, RUNNER_HOST_TOKEN
from winter_fleet.foundation.worker_identity import IDENTITY_VARIABLES

_log = get_logger("winter_fleet.runner.process")

#: The search path every child's ``PATH`` is composed into from ``path_prepend``.
PATH_VARIABLE = "PATH"
# SAFETY: `ANTHROPIC_MODEL` and family must stay absent — here, in `[worker]
# env_passthrough`, and in the worker-only layer — they override the model a resumed session restores.
BASE_ALLOWLIST_VARS: tuple[str, ...] = (PATH_VARIABLE, "HOME", "USER", "LANG", "TERM", "TMPDIR")
# ``LC_*`` locale vars are a family, not a fixed set of names, so they are matched by
# prefix rather than enumerated in ``BASE_ALLOWLIST_VARS``.
LOCALE_PREFIX = "LC_"
#: The shell a worker's Bash tool runs under when ``[worker] shell`` is unset — workers are written assuming bash.
DEFAULT_WORKER_SHELL = "/bin/bash"
#: Claude Code's supported shell override; preferred over ``SHELL``, which may be the daemon's own zsh.
CLAUDE_CODE_SHELL_VARIABLE = "CLAUDE_CODE_SHELL"
#: The prefix of the exporter names a worker never takes from the worker-only layer while runner tracing is on.
OTEL_PREFIX = "OTEL_"
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Why the runner refuses a worker-only name, or ``None`` when it accepts it.
NameRefusal = Callable[[str], "str | None"]


def _refuse_nothing(name: str) -> str | None:
    return None


def is_env_name(name: str) -> bool:
    return _ENV_NAME.match(name) is not None


class IEnvFileText(Protocol):
    """Reads a ``[worker] env_file``'s text, raising ``OSError`` or ``UnicodeDecodeError`` when it cannot."""

    def read(self, path: str) -> str: ...


class WorkerEnvFileError(RuntimeError):
    """``[worker] env_file`` could not be read, or states a line or name the runner refuses; the launch fails."""


@domain_model
@dataclass(frozen=True)
class ChildEnv:
    """A resolved child environment — the only form the launch seam's ``env`` takes, so no caller hands a child a
    raw mapping. Any per-launch variable beyond a profile is an explicit :meth:`adding`."""

    pairs: tuple[tuple[str, str], ...]

    @classmethod
    def operator_shell(cls, additions: Mapping[str, str]) -> ChildEnv:
        """The operator's own shell env layered with ``additions`` — only for a foreground child run in the
        operator's terminal, whose base env is the operator's shell by contract."""
        return cls(tuple({**os.environ, **additions}.items()))

    def adding(self, extra: Mapping[str, str]) -> ChildEnv:
        return ChildEnv(tuple({**dict(self.pairs), **extra}.items()))

    def for_check(self) -> ChildEnv:
        """Retain configured tools, excluding identity and credentials even if named in passthrough."""
        # Identity is the enumerated names in both spellings, never the `WR_` prefix the runner's settings share.
        legacy = ("BLIZZARD_LEASE_", "BLIZZARD_SESSION_", "BLIZZARD_ROUTE_", "BLIZZARD_RUNNER_", "BLIZZARD_CHUNK_")
        credentials = {"TOKEN", "AUTH", "SECRET", "PASSWORD", "CREDENTIAL", "CREDENTIALS"}
        return ChildEnv(
            tuple(
                (name, value)
                for name, value in self.pairs
                if name not in IDENTITY_VARIABLES
                and not name.startswith(legacy)
                and not name.endswith(("_API_KEY", "_PRIVATE_KEY", "_ACCESS_KEY"))
                and credentials.isdisjoint(name.split("_"))
            )
        )

    def current(self) -> ChildEnv:
        """A fixed profile is its own profile in force."""
        return self

    @property
    def variables(self) -> dict[str, str]:
        return dict(self.pairs)


class IToolProfile(Protocol):
    """The tool profile in force: what a tool child takes at the moment it launches."""

    def current(self) -> ChildEnv: ...


class ToolProfileHolder:
    """The host's own tool profile in force, held for its tool children and replaced by the host tick from each
    pass's snapshot, so a child takes the profile in force when it launches and a running one keeps its own."""

    def __init__(self, env: ChildEnv) -> None:
        self._env = env
        self._lock = threading.Lock()

    def current(self) -> ChildEnv:
        with self._lock:
            return self._env

    def hold(self, env: ChildEnv) -> None:
        with self._lock:
            self._env = env


@domain_model
@dataclass(frozen=True)
class AllowlistedEnv:
    """The child env built from the base allowlist + ``LC_*`` + the operator's passthrough,
    with ``path_prepend`` leading ``PATH`` (``[worker] path_prepend``).

    Never a full ``os.environ`` copy (``bzh:worker-env-allowlist``) — see the module docstring."""

    passthrough: tuple[str, ...]
    #: Absolute directories, already validated, led onto every child's ``PATH`` ahead of the daemon's own.
    path_prepend: tuple[str, ...] = ()
    #: The absolute shell a worker's Bash tool runs under (``[worker] shell``).
    shell: str = DEFAULT_WORKER_SHELL
    #: The worker-only values (``[worker] env``), already judged by the parse; they win a name ``env_file`` states.
    values: tuple[tuple[str, str], ...] = ()
    #: The absolute ``KEY=VALUE`` file of worker-only values (``[worker] env_file``), read at each worker launch.
    env_file: str | None = None
    #: The refused names, judged against each ``env_file`` line.
    refusal: NameRefusal = _refuse_nothing
    #: Whether runner tracing is on, which withholds every ``OTEL_*`` name in the worker-only layer.
    withhold_otel: bool = False

    @classmethod
    def of(
        cls,
        passthrough: Sequence[str],
        *,
        path_prepend: Sequence[str] = (),
        shell: str = DEFAULT_WORKER_SHELL,
        values: Mapping[str, str] | None = None,
        env_file: str | None = None,
        refusal: NameRefusal = _refuse_nothing,
        withhold_otel: bool = False,
    ) -> AllowlistedEnv:
        return cls(
            tuple(passthrough),
            tuple(path_prepend),
            shell,
            tuple((values or {}).items()),
            env_file,
            refusal,
            withhold_otel,
        )

    @property
    def variables(self) -> dict[str, str]:  # ast-grep-ignore: bzh:property-delegates
        names = set(BASE_ALLOWLIST_VARS) | set(self.passthrough)
        env = {name: os.environ[name] for name in names if name in os.environ}
        env.update((k, v) for k, v in os.environ.items() if k.startswith(LOCALE_PREFIX))
        if self.path_prepend:
            env[PATH_VARIABLE] = self._composed_path()
        return env

    def tool(self) -> ChildEnv:
        """The tool profile: the allowlist alone, never a lease identity, lease token or tracing exporter."""
        return ChildEnv(tuple(self.variables.items()))

    def worker(self, identity: Mapping[str, str], env_file_text: IEnvFileText) -> ChildEnv:
        """The worker profile: the tool profile plus the worker-only layer, the configured shell, and the per-spawn
        ``identity`` a worker reads to reach its runner."""
        return worker_profile(self.tool(), self.worker_overlay(env_file_text), self.shell, identity)

    def sentinel(
        self, env_file_text: IEnvFileText, *, sign_in_env: Sequence[str], sentinel_env: Sequence[str]
    ) -> ChildEnv:
        """Resolve worker sources in precedence order, admitting only session credentials and configured names."""
        reserved = {
            "WH_TOKEN",
            "BZ_HUB_TOKEN",
            "WR_HUB_TOKEN",
            RUNNER_HOST_TOKEN.name,
            RUNNER_HOST_TOKEN.legacy,
            "WR_SENTINEL_SOCKET",
            "WR_SENTINEL_SECRET",
            *IDENTITY_VARIABLES,
        }
        allowed = (set(sign_in_env) | set(sentinel_env)) - reserved
        base = replace(self, passthrough=()).tool()
        resolved = {**self.variables, **self.worker_overlay(env_file_text)}
        return base.adding(
            {
                name: value
                for name, value in resolved.items()
                if name in allowed and not name.startswith((HUB_TOKEN_PREFIX.name, HUB_TOKEN_PREFIX.legacy))
            }
        )

    def worker_overlay(self, env_file_text: IEnvFileText) -> dict[str, str]:
        """The worker-only layer — ``env_file``'s values, then ``values`` over them — which no tool child takes.
        Reads ``env_file``, raising :class:`WorkerEnvFileError` naming it when it is unreadable or states a refused
        name. While runner tracing is on, every ``OTEL_*`` name is dropped with a warning."""
        overlay = {**self._file_values(env_file_text), **dict(self.values)}
        if self.withhold_otel and (dropped := sorted(name for name in overlay if name.startswith(OTEL_PREFIX))):
            _log.warning(
                "[worker] env and env_file OTEL_* names are dropped while tracing is on: %s", ", ".join(dropped)
            )
            for name in dropped:
                del overlay[name]
        return overlay

    def _file_values(self, env_file_text: IEnvFileText) -> dict[str, str]:
        if self.env_file is None:
            return {}
        try:
            text = env_file_text.read(self.env_file)
        except (OSError, UnicodeDecodeError) as exc:
            raise WorkerEnvFileError(f"[worker] env_file {self.env_file} is unreadable: {exc}") from exc
        values: dict[str, str] = {}
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            name, equals, value = stripped.partition("=")
            name = name.strip()
            if not equals or not is_env_name(name):
                raise WorkerEnvFileError(f"[worker] env_file {self.env_file} line {number} is not a KEY=VALUE line")
            if reason := self.refusal(name):
                raise WorkerEnvFileError(f"[worker] env_file {self.env_file} line {number}: {name} {reason}")
            values[name] = value
        return values

    def _composed_path(self) -> str:
        """Configured entries first, in listed order, each once; a daemon ``PATH`` element
        equal to a prepended entry is dropped; no daemon ``PATH`` yields the prepend alone."""
        prepend = list(dict.fromkeys(self.path_prepend))
        daemon_entries = os.environ.get(PATH_VARIABLE, "").split(os.pathsep) if PATH_VARIABLE in os.environ else []
        rest = [entry for entry in daemon_entries if entry not in prepend]
        return os.pathsep.join(prepend + rest)


def worker_profile(tool: ChildEnv, overlay: Mapping[str, str], shell: str, identity: Mapping[str, str]) -> ChildEnv:
    """The tool profile, the configured ``shell``, the per-spawn ``identity``, and the worker-only ``overlay``. The
    overlay is laid last so it wins a name the identity copied from the tool profile; it states no name the runner
    writes, which the refusals keep out of it."""
    return tool.adding({CLAUDE_CODE_SHELL_VARIABLE: shell, **identity, **overlay})
