"""The runner-spawned-child environment allowlist (``bzh:worker-env-allowlist``).

The one builder every runner-launched child's env comes from: the **tool profile** for the runner's own tools, the
**worker profile** for worker, judge and resume spawns, which add the per-spawn identity. Never a full ``os.environ``
copy: anything not named here — foremost a daemon credential — is absent from every child by construction."""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from blizzard.foundation.roles import domain_model

# SAFETY: `ANTHROPIC_MODEL` and family must stay absent — here and in `[worker]
# env_passthrough` — they override the model a resumed session restores.
BASE_ALLOWLIST_VARS: tuple[str, ...] = ("PATH", "HOME", "USER", "LANG", "TERM", "TMPDIR")
# ``LC_*`` locale vars are a family, not a fixed set of names, so they are matched by
# prefix rather than enumerated in ``BASE_ALLOWLIST_VARS``.
LOCALE_PREFIX = "LC_"
#: The shell a worker's Bash tool runs under when ``[worker] shell`` is unset — workers are written assuming bash.
DEFAULT_WORKER_SHELL = "/bin/bash"
#: Claude Code's supported shell override; preferred over ``SHELL``, which may be the daemon's own zsh.
CLAUDE_CODE_SHELL_VARIABLE = "CLAUDE_CODE_SHELL"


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
        identity = ("BLIZZARD_LEASE_", "BLIZZARD_SESSION_", "BLIZZARD_ROUTE_", "BLIZZARD_RUNNER_", "BLIZZARD_CHUNK_")
        credentials = {"TOKEN", "AUTH", "SECRET", "PASSWORD", "CREDENTIAL", "CREDENTIALS"}
        return ChildEnv(
            tuple(
                (name, value)
                for name, value in self.pairs
                if not name.startswith(identity)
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

    @classmethod
    def of(
        cls, passthrough: Sequence[str], *, path_prepend: Sequence[str] = (), shell: str = DEFAULT_WORKER_SHELL
    ) -> AllowlistedEnv:
        return cls(tuple(passthrough), tuple(path_prepend), shell)

    @property
    def variables(self) -> dict[str, str]:  # ast-grep-ignore: bzh:property-delegates
        names = set(BASE_ALLOWLIST_VARS) | set(self.passthrough)
        env = {name: os.environ[name] for name in names if name in os.environ}
        env.update((k, v) for k, v in os.environ.items() if k.startswith(LOCALE_PREFIX))
        if self.path_prepend:
            env["PATH"] = self._composed_path()
        return env

    def tool(self) -> ChildEnv:
        """The tool profile: the allowlist alone, never a lease identity, lease token or tracing exporter."""
        return ChildEnv(tuple(self.variables.items()))

    def worker(self, identity: Mapping[str, str]) -> ChildEnv:
        """The worker profile: the tool profile plus the configured shell and the per-spawn ``identity`` a
        worker reads to reach its runner."""
        return self.tool().adding({CLAUDE_CODE_SHELL_VARIABLE: self.shell, **identity})

    def _composed_path(self) -> str:
        """Configured entries first, in listed order, each once; a daemon ``PATH`` element
        equal to a prepended entry is dropped; no daemon ``PATH`` yields the prepend alone."""
        prepend = list(dict.fromkeys(self.path_prepend))
        daemon_entries = os.environ.get("PATH", "").split(os.pathsep) if "PATH" in os.environ else []
        rest = [entry for entry in daemon_entries if entry not in prepend]
        return os.pathsep.join(prepend + rest)
