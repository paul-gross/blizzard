"""The environment variables a hub or a runner host reads under two names: its Winter name and the deprecated
Blizzard name it replaces.

Either name alone supplies the setting. Both set must agree, or the read refuses naming the two variables and never a
value, so a refusal leaks no secret."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from winter_fleet.foundation.roles import domain_model


class SettingConflict(RuntimeError):
    """Two sources of one setting disagree; the message names each source, never a value."""

    def __init__(self, first: str, second: str, *, files: bool = False, write: bool = False) -> None:
        self.sources = (first, second)
        if write:
            super().__init__(f"{first} and {second} are both present; remove {second} before a write")
        elif files:
            super().__init__(f"{first} and {second} are both present and differ; keep only {first}")
        else:
            super().__init__(f"{first} and {second} are both set and disagree; set only {first}")


@domain_model
@dataclass(frozen=True)
class SettingName:
    """A setting's Winter variable ``name`` and the deprecated ``legacy`` variable that supplies it until removal."""

    name: str
    legacy: str
    #: Whether two spellings carry the same typed value, when the setting admits more than one; exact otherwise.
    same: Callable[[str, str], bool] | None = field(default=None, compare=False)

    def read(
        self, environ: Mapping[str, str] | None = None, *, same: Callable[[str, str], bool] | None = None
    ) -> str | None:
        """The value one of the names carries, or ``None`` when neither is set. With both set, the values must be
        equal — as exact strings, or by ``same`` when the setting's typed value admits several spellings — else
        :class:`SettingConflict`."""
        values = os.environ if environ is None else environ
        same = same or self.same
        new = values.get(self.name)
        old = values.get(self.legacy)
        if new is not None and old is not None and new != old and not (same is not None and same(new, old)):
            raise SettingConflict(self.name, self.legacy)
        return old if new is None else new

    @property
    def envvars(self) -> tuple[str, str]:
        """Both names, the Winter one first: what a click option reading the setting takes as ``envvar``."""
        return (self.name, self.legacy)

    def source(self, environ: Mapping[str, str] | None = None) -> str | None:
        """The variable :meth:`read` takes its value from, or ``None`` when neither is set."""
        values = os.environ if environ is None else environ
        if self.name in values:
            return self.name
        return self.legacy if self.legacy in values else None


def _same_url(first: str, second: str) -> bool:
    return first.rstrip("/") == second.rstrip("/")


def _same_integer(first: str, second: str) -> bool:
    try:
        return int(first) == int(second)
    except ValueError:
        return False


def _same_switch(first: str, second: str) -> bool:
    """Any non-empty value turns a switch on, so two non-empty spellings say the same."""
    return bool(first) == bool(second)


def _same_milliseconds(first: str, second: str) -> bool:
    return first.isdigit() and second.isdigit() and int(first) == int(second)


# Hub: its root, bind address and store.
HUB_DIR: Final = SettingName("WH_DIR", "BZ_HUB_DIR")
HUB_HOST: Final = SettingName("WH_HOST", "BZ_HUB_HOST")
HUB_PORT: Final = SettingName("WH_PORT", "BZ_HUB_PORT", _same_integer)
HUB_DB_URL: Final = SettingName("WH_DB_URL", "BZ_HUB_DB_URL")
HUB_SECRET_KEY: Final = SettingName("WH_SECRET_KEY", "BZ_HUB_SECRET_KEY")
HUB_SECRET_KEY_PREVIOUS: Final = SettingName("WH_SECRET_KEY_PREVIOUS", "BZ_HUB_SECRET_KEY_PREVIOUS")
HUB_EGRESS_PATH_KEY: Final = SettingName("WH_EGRESS_PATH_KEY", "BZ_EGRESS_PATH_KEY")
HUB_OAUTH_GITHUB_SECRET: Final = SettingName("WH_OAUTH_GITHUB_SECRET", "BZ_OAUTH_GITHUB_SECRET")
HUB_FORGE_URL: Final = SettingName("WH_FORGE_URL", "BZ_FORGE_URL")
HUB_FORGE_OWNER: Final = SettingName("WH_FORGE_OWNER", "BZ_FORGE_OWNER")
HUB_FORGE_BASE_BRANCH: Final = SettingName("WH_FORGE_BASE_BRANCH", "BZ_FORGE_BASE_BRANCH")
HUB_FORGE_TOKEN: Final = SettingName("WH_FORGE_TOKEN", "BZ_FORGE_TOKEN")
HUB_LOG_FORMAT: Final = SettingName("WH_LOG_FORMAT", "BZ_LOG_FORMAT")
HUB_STRICT_CONFIG: Final = SettingName("WH_STRICT_CONFIG", "BLIZZARD_STRICT_CONFIG")
HUB_TRACE_DEBUG: Final = SettingName("WH_TRACE_DEBUG", "BLIZZARD_TRACE_DEBUG", _same_switch)
HUB_TRACE_SEND_CAP_MS: Final = SettingName("WH_TRACE_SEND_CAP_MS", "BLIZZARD_TRACE_SEND_CAP_MS", _same_milliseconds)
# The operator's hub, which a runner host also names when it first joins one.
HUB_URL: Final = SettingName("WH_URL", "BZ_HUB_URL", _same_url)
HUB_TENANT: Final = SettingName("WH_TENANT", "BZ_HUB_TENANT")

# Runner host: its root, local API, bind address and seeded runner defaults.
RUNNER_DIR: Final = SettingName("WR_DIR", "BZ_RUNNER_DIR")
RUNNER_URL: Final = SettingName("WR_URL", "BZ_RUNNER_URL", _same_url)
RUNNER_HOST: Final = SettingName("WR_HOST", "BZ_RUNNER_HOST")
RUNNER_PORT: Final = SettingName("WR_PORT", "BZ_RUNNER_PORT", _same_integer)
RUNNER_PUBLIC_URL: Final = SettingName("WR_PUBLIC_URL", "BZ_RUNNER_PUBLIC_URL")
RUNNER_GATES: Final = SettingName("WR_GATES", "BZ_RUNNER_GATES")
RUNNER_PROMPT: Final = SettingName("WR_PROMPT", "BZ_RUNNER_PROMPT")
RUNNER_ENV_PASSTHROUGH: Final = SettingName("WR_ENV_PASSTHROUGH", "BZ_RUNNER_ENV_PASSTHROUGH")
RUNNER_SESSION_SECRET: Final = SettingName("WR_SESSION_SECRET", "BZ_RUNNER_SESSION_SECRET")
RUNNER_TRANSCRIPTS_ROOT: Final = SettingName("WR_TRANSCRIPTS_ROOT", "BZ_TRANSCRIPTS_ROOT")
RUNNER_HARNESS_BINARY: Final = SettingName("WR_HARNESS_BINARY", "BZ_HARNESS_BINARY")
RUNNER_HOST_TOKEN: Final = SettingName("WR_HOST_TOKEN", "BZ_HOST_TOKEN")
RUNNER_HOST_SECRET_KEY: Final = SettingName("WR_HOST_SECRET_KEY", "BZ_HOST_SECRET_KEY")
RUNNER_HOST_SECRET_KEY_PREVIOUS: Final = SettingName("WR_HOST_SECRET_KEY_PREVIOUS", "BZ_HOST_SECRET_KEY_PREVIOUS")
RUNNER_LOG_FORMAT: Final = SettingName("WR_LOG_FORMAT", "BZ_LOG_FORMAT")
RUNNER_STRICT_CONFIG: Final = SettingName("WR_STRICT_CONFIG", "BLIZZARD_STRICT_CONFIG")
RUNNER_TRACE_DEBUG: Final = SettingName("WR_TRACE_DEBUG", "BLIZZARD_TRACE_DEBUG", _same_switch)
RUNNER_TRACE_SEND_CAP_MS: Final = SettingName("WR_TRACE_SEND_CAP_MS", "BLIZZARD_TRACE_SEND_CAP_MS", _same_milliseconds)

#: What a runner's hub token variable starts with under each name; the runner's normalised name follows.
HUB_TOKEN_PREFIX: Final = SettingName("WR_HUB_TOKEN_", "BZ_HUB_TOKEN_")


@domain_model
@dataclass(frozen=True)
class RoleSettings:
    """What one role's process reads under two names: every pair, and the diagnostics settings it reads by role."""

    pairs: tuple[SettingName, ...]
    log_format: SettingName
    strict_config: SettingName
    trace_debug: SettingName
    trace_send_cap_ms: SettingName


#: The hub process's settings, and the runner host process's.
HUB_SETTINGS: Final = RoleSettings(
    pairs=(
        HUB_DIR,
        HUB_HOST,
        HUB_PORT,
        HUB_DB_URL,
        HUB_SECRET_KEY,
        HUB_SECRET_KEY_PREVIOUS,
        HUB_EGRESS_PATH_KEY,
        HUB_OAUTH_GITHUB_SECRET,
        HUB_FORGE_URL,
        HUB_FORGE_OWNER,
        HUB_FORGE_BASE_BRANCH,
        HUB_FORGE_TOKEN,
        HUB_LOG_FORMAT,
        HUB_STRICT_CONFIG,
        HUB_TRACE_DEBUG,
        HUB_TRACE_SEND_CAP_MS,
        HUB_URL,
        HUB_TENANT,
    ),
    log_format=HUB_LOG_FORMAT,
    strict_config=HUB_STRICT_CONFIG,
    trace_debug=HUB_TRACE_DEBUG,
    trace_send_cap_ms=HUB_TRACE_SEND_CAP_MS,
)
RUNNER_SETTINGS: Final = RoleSettings(
    pairs=(
        RUNNER_DIR,
        RUNNER_URL,
        RUNNER_HOST,
        RUNNER_PORT,
        RUNNER_PUBLIC_URL,
        RUNNER_GATES,
        RUNNER_PROMPT,
        RUNNER_ENV_PASSTHROUGH,
        RUNNER_SESSION_SECRET,
        RUNNER_TRANSCRIPTS_ROOT,
        RUNNER_HARNESS_BINARY,
        RUNNER_HOST_TOKEN,
        RUNNER_HOST_SECRET_KEY,
        RUNNER_HOST_SECRET_KEY_PREVIOUS,
        RUNNER_LOG_FORMAT,
        RUNNER_STRICT_CONFIG,
        RUNNER_TRACE_DEBUG,
        RUNNER_TRACE_SEND_CAP_MS,
        HUB_URL,
    ),
    log_format=RUNNER_LOG_FORMAT,
    strict_config=RUNNER_STRICT_CONFIG,
    trace_debug=RUNNER_TRACE_DEBUG,
    trace_send_cap_ms=RUNNER_TRACE_SEND_CAP_MS,
)

#: A secret variable a config key names by default, by either of its names: a key naming either reads the pair. A key
#: naming any other variable reads that variable alone.
_DEFAULT_SECRET_VARIABLES: Final[Mapping[str, SettingName]] = {
    name: pair
    for pair in (HUB_EGRESS_PATH_KEY, HUB_OAUTH_GITHUB_SECRET, RUNNER_SESSION_SECRET)
    for name in (pair.name, pair.legacy)
}


def legacy_name(variable: str) -> str | None:
    """The deprecated name of a Winter variable a runner host reads its tokens from, or ``None`` when it has none:
    ``WR_HOST_TOKEN``'s ``BZ_HOST_TOKEN``, and ``WR_HUB_TOKEN_<NAME>``'s ``BZ_HUB_TOKEN_<NAME>``."""
    if variable == RUNNER_HOST_TOKEN.name:
        return RUNNER_HOST_TOKEN.legacy
    if variable.startswith(HUB_TOKEN_PREFIX.name):
        return HUB_TOKEN_PREFIX.legacy + variable.removeprefix(HUB_TOKEN_PREFIX.name)
    return None


def token_setting(variable: str) -> SettingName | None:
    """``variable`` paired with its deprecated name, or ``None`` when it has none."""
    legacy = legacy_name(variable)
    return None if legacy is None else SettingName(variable, legacy)


def named_secret(variable: str, environ: Mapping[str, str] | None = None) -> str | None:
    """The value of the variable a config key names; a default secret variable reads its pair."""
    pair = _DEFAULT_SECRET_VARIABLES.get(variable)
    if pair is not None:
        return pair.read(environ)
    return (os.environ if environ is None else environ).get(variable)


def resolved(pairs: tuple[SettingName, ...], environ: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``environ`` in which each pair set under either name carries its value under its Winter name, so a
    reader by name reads only the Winter one; :class:`SettingConflict` when a pair disagrees."""
    view = dict(environ)
    for pair in pairs:
        value = pair.read(environ)
        if value is not None:
            view[pair.name] = value
    return view


def refuse_conflicts(role: RoleSettings, environ: Mapping[str, str] | None = None) -> None:
    """Raise :class:`SettingConflict` for the first of the role's pairs whose two names disagree."""
    for pair in role.pairs:
        pair.read(environ)
    _refuse_token_conflicts(role.pairs, environ)


def _refuse_token_conflicts(pairs: tuple[SettingName, ...], environ: Mapping[str, str] | None) -> None:
    if RUNNER_HOST_TOKEN not in pairs:
        return
    values = os.environ if environ is None else environ
    for variable in values:
        if variable.startswith(HUB_TOKEN_PREFIX.name):
            suffix = variable.removeprefix(HUB_TOKEN_PREFIX.name)
            SettingName(variable, HUB_TOKEN_PREFIX.legacy + suffix).read(values)


@domain_model
@dataclass(frozen=True)
class ConfigFileName:
    """A runtime root's config file under its Winter ``name`` and its deprecated ``legacy`` name."""

    name: str
    legacy: str

    def resolve(self, root: Path) -> Path:
        """The file under ``root`` the daemon reads and writes: the legacy file while it alone exists, else the
        Winter one — absent both, the path a fresh ``init`` writes. Both present must hold the same bytes, else
        :class:`SettingConflict`, so one file stays the root's writable config."""
        new = root / self.name
        old = root / self.legacy
        if not old.is_file():
            return new
        if not new.is_file():
            return old
        if new.read_bytes() != old.read_bytes():
            raise SettingConflict(str(new), str(old), files=True)
        return new

    def writable(self, root: Path) -> Path:
        """The file a write under ``root`` targets: the one present, or the Winter one when neither is. Both present
        leaves no single owner to write, so :class:`SettingConflict`."""
        new = root / self.name
        old = root / self.legacy
        if new.is_file() and old.is_file():
            raise SettingConflict(str(new), str(old), write=True)
        return old if old.is_file() else new

    def present(self, root: Path) -> bool:
        """Whether ``root`` holds the file under either name."""
        return (root / self.name).is_file() or (root / self.legacy).is_file()


HUB_CONFIG_FILE: Final = ConfigFileName("winter-hub.toml", "blizzard-hub.toml")
HOST_CONFIG_FILE: Final = ConfigFileName("winter-host.toml", "blizzard-host.toml")
