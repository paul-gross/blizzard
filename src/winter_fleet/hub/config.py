"""Hub runtime configuration — resolved from a runtime directory.

The store URL is the single portability knob (``bzh:sql-portable``): the sqlite
default lives under the data dir, and postgres is the same config with a different
URL. The bind port falls back to ``WH_PORT``. There is no stdlib TOML writer, so
:meth:`HubConfig.to_toml` hand-rolls the emit."""

from __future__ import annotations

import json
import math
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal, cast, overload
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

from winter_fleet.foundation.config_keys import ConfigRegistry, ConfigView, InvalidConfigValue, UndeclaredConfigKey
from winter_fleet.foundation.flags import (
    FlagRegistry,
    FlagResolution,
    HeldKey,
    held_keys,
    parse_overrides,
    resolve_for_keys,
)
from winter_fleet.foundation.forwarded import TrustedProxies
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.setting_names import (
    HUB_CONFIG_FILE,
    HUB_DB_URL,
    HUB_FORGE_BASE_BRANCH,
    HUB_FORGE_OWNER,
    HUB_FORGE_TOKEN,
    HUB_FORGE_URL,
    HUB_HOST,
    HUB_PORT,
    SettingConflict,
    SettingName,
)
from winter_fleet.foundation.toml_emit import default_line
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.hub.auth.throttle import DEFAULT_CAPACITY, DEFAULT_REFILL_SECONDS
from winter_fleet.hub.config_defaults import (
    AUTH_MODE_NONE,
    AUTH_MODE_OAUTH,
    DEFAULT_ACTION_PASS_SECONDS,
    DEFAULT_ANNOTATION_INTERVAL_SECONDS,
    DEFAULT_CLOSE_FORGE_WRITES_ENABLED,
    DEFAULT_DELIVERY_INTERVAL_SECONDS,
    DEFAULT_FOLLOW_LATEST,
    DEFAULT_HOST,
    DEFAULT_NODE_BOUNCE_CAP,
    DEFAULT_NODE_CI_RERUNS,
    DEFAULT_NODE_PARK_FLOOR_SECONDS,
    DEFAULT_NODE_POLL_INTERVAL_SECONDS,
    DEFAULT_NODE_POLL_TIMEOUT_SECONDS,
    DEFAULT_NODE_STUCK_TURNS,
    DEFAULT_PORT,
    DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS,
    DEFAULT_RUNNER_USAGE_STALE_AFTER_SECONDS,
    DEFAULT_SESSION_IDLE_SECONDS,
    DEFAULT_SESSION_MAX_AGE_SECONDS,
    DEFAULT_SWEEP_INTERVALS,
)
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.domain.config.legacy_keys import (
    LEGACY_FORGE_VARIABLES,
    LegacyKeys,
    WorkSourceConfig,
)
from winter_fleet.hub.domain.config.work_sources import KNOWN_WORK_SOURCE_PROVIDERS
from winter_fleet.hub.domain.delivery.node_defaults import HubNodeDefaults
from winter_fleet.hub.domain.execution.auth.produces import PRODUCES_ENFORCE, PRODUCES_WARN
from winter_fleet.hub.domain.execution.auth.route import ROUTE_TOKEN_ENFORCE, ROUTE_TOKEN_WARN
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.observability.egress.config import EGRESS_DATASETS, EgressConfig
from winter_fleet.hub.domain.observability.transcripts import TranscriptCaps
from winter_fleet.hub.domain.sweeps.names import SweepMode, SweepModes, SweepName
from winter_fleet.hub.layout import DATA_DIRNAME, STORE_FILENAME

# The modes the route-capability-token brake accepts; the modes themselves live beside the check.
_KNOWN_ROUTE_TOKEN_MODES = {ROUTE_TOKEN_WARN, ROUTE_TOKEN_ENFORCE}

# The modes the produces-artifact brake accepts, likewise.
_KNOWN_PRODUCES_MODES = {PRODUCES_WARN, PRODUCES_ENFORCE}

_REQUIRED_WORK_SOURCE_KEYS = ("name", "provider", "repo", "token_env")

# `[[work_source]]`'s pre-rename name — deliberately *not* aliased; pinned by
# `tests/unit/test_config.py::test_a_leftover_pm_source_block_fails_the_load_naming_the_new_key`.
RENAMED_WORK_SOURCE_KEY = "pm_source"

_KNOWN_AUTH_MODES = {AUTH_MODE_NONE, AUTH_MODE_OAUTH}

#: The longest span a ``timedelta`` holds, in whole seconds — the ceiling of every seconds key read as one.
_MAX_TIMEDELTA_SECONDS = timedelta.max.days * 86400 + timedelta.max.seconds

# `[tracing]` keys only the runner acts on, declared deprecated with their `winter-host.toml` home as `replaced_by`:
# a hub file carrying one fails the load, naming the file that owns it.
RUNNER_ONLY_TRACING_KEYS = ("worker_programs", "worker_program_services", "harness_telemetry")


def bootstrap_document(document: Mapping[str, object]) -> dict[str, object]:
    """The file inputs needed to locate the store, including legacy-key refusals."""
    result = {key: document[key] for key in ("db_url", "host", "port", RENAMED_WORK_SOURCE_KEY) if key in document}
    tracing = document.get("tracing")
    if isinstance(tracing, dict):
        result["tracing"] = {
            key: tracing[key]
            for key in (*RUNNER_ONLY_TRACING_KEYS, "platform", "platform_sample_ratio")
            if key in tracing
        }
    return result


def _replaced_by(registry: ConfigRegistry, path: str) -> str:
    """The home a deprecated key names through its registry declaration."""
    declared = registry.key(path)
    if declared is None or declared.replaced_by is None:
        raise UndeclaredConfigKey(path, registry.name)
    return declared.replaced_by


# `[[auth.oauth.provider]]` required keys — structural presence only;
# secret resolution and `type`/`issuer` validation happen where a provider is consumed.
_REQUIRED_OAUTH_PROVIDER_KEYS = ("name", "type", "display_name", "client_id", "client_secret_env")

# Emitted when `[auth]` carries no configured login provider, so the block stays
# discoverable under `mode = "none"`.
_AUTH_OAUTH_PROVIDER_EXAMPLE_COMMENT = """
# Uncomment and edit to declare an OAuth login provider — consumed once `mode =
# "oauth"` and a login mechanism exist; parsed-and-carried here so the
# config schema is stable ahead of that.
#
# [[auth.oauth.provider]]
# name = "github"                    # the provider's identity; identities key on it
# type = "github"                    # "github" or "oidc"
# display_name = "GitHub"            # the login button's label
# client_id = "..."                  # the OAuth app's client id
# client_secret_env = "WH_OAUTH_GITHUB_SECRET"  # names an env var — the secret itself
#                                                 # lives in this runtime's env file
# issuer = "https://accounts.example.com"        # oidc only: the discovery issuer
# api_base = "https://ghe.example.internal"       # optional: override the provider's
#                                                  # default host (github type only)
# emails_authoritative = false       # oidc only: true lets the issuer's verified email
#                                    # accept an invitation, claim auth.superuser and link
#                                    # to the account holding it; false signs in only
#                                    # identities already linked to a user. Set it only for
#                                    # a directory trusted for every address it vouches for
"""


class ConfigError(RuntimeError):
    """A runtime directory is missing its config — it was never initialized."""


def config_path(root: Path) -> Path:
    """The config file ``root`` reads: the Winter-named file, or the legacy one while it alone exists — absent both,
    the one ``init`` writes. Both present and different is a :class:`ConfigError`."""
    try:
        return HUB_CONFIG_FILE.resolve(root)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc


@domain_model
@dataclass(frozen=True)
class Env:
    """The environment overrides ``scaffold`` and ``load`` both resolve through, so a
    container's very first boot and every later one fail identically on a bad value."""

    values: Mapping[str, str] = field(default_factory=lambda: os.environ)

    @overload
    def text(self, setting: SettingName) -> str | None: ...

    @overload
    def text(self, setting: SettingName, default: str) -> str: ...

    def text(self, setting: SettingName, default: str | None = None) -> str | None:
        try:
            value = setting.read(self.values)
        except SettingConflict as exc:
            raise ConfigError(str(exc)) from exc
        return default if value is None else value

    def port(self, fallback: int) -> int:
        """The bind port, naming the variable on a malformed value; both names must give the same port."""
        try:
            raw = HUB_PORT.read(self.values)
        except SettingConflict as exc:
            raise ConfigError(str(exc)) from exc
        if raw is None:
            return fallback
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigError(f"{HUB_PORT.source(self.values)} must be an integer, got {raw!r}") from exc


@domain_model
@dataclass(frozen=True)
class StoreUrl:
    """A resolved store URL (``bzh:sql-portable``) and the sqlite file, if any, it names."""

    url: str

    @property
    def path(self) -> Path | None:  # ast-grep-ignore: bzh:property-delegates
        """``None`` for a non-sqlite backend (external by nature, so there is nothing to
        compare against) or an in-memory store, neither of which has a path to confine."""
        url = make_url(self.url)
        if url.get_backend_name() != "sqlite" or url.database in (None, ":memory:"):
            return None
        return Path(url.database)

    def confine(self, root: Path) -> None:
        """Refuse a sqlite path resolving outside ``root`` — a config carrying
        another runtime root's absolute store path would silently operate on that database
        once copied. A relative path resolves against the cwd, not ``root``, and is left alone."""
        path = self.path
        if path is None or not path.is_absolute():
            return
        try:
            path.resolve().relative_to(root.resolve())
        except ValueError as exc:
            raise ConfigError(
                f"{root}'s config names a db_url outside this directory: {path} — a copied or "
                "moved store directory would silently operate on the original database. Pass "
                "--allow-external-db to use it anyway."
            ) from exc


def _work_sources(document: ConfigView) -> tuple[WorkSourceConfig, ...]:
    """Validate and project ``[[work_source]]`` entries; each rejection names
    the offending entry rather than failing generically."""
    raw_sources = as_list(document.get("work_source", []))
    if raw_sources is None:
        return ()
    sources: list[WorkSourceConfig] = []
    seen_names: set[str] = set()
    seen_provider_repo: set[tuple[str, str]] = set()
    for raw_entry in raw_sources:
        if as_table(raw_entry) is None:
            raise ConfigError(f"[[work_source]] entry must be a table, got {raw_entry!r}")
        entry = document.element("work_source", raw_entry)
        missing = [key for key in _REQUIRED_WORK_SOURCE_KEYS if key not in entry]
        if missing:
            raise ConfigError(f"[[work_source]] entry is missing required key(s) {missing}: {raw_entry!r}")
        name = str(entry.get("name"))
        provider = str(entry.get("provider"))
        repo = str(entry.get("repo"))
        token_env = str(entry.get("token_env"))
        if ":" in name:
            # A colon in a source name breaks the ingest-token grammar's first-colon split.
            raise ConfigError(f"[[work_source]] name {name!r} must not contain ':'")
        if name == RESERVED_HUB_SOURCE_NAME:
            # The built-in, always-seated source — a configured entry
            # of the same name would collide with it.
            raise ConfigError(f"[[work_source]] name {name!r} is reserved for the built-in hub source")
        if name in seen_names:
            raise ConfigError(f"duplicate [[work_source]] name {name!r}")
        seen_names.add(name)
        if "close" in entry:
            # Close intents have no per-source configuration key.
            raise ConfigError(f"[[work_source]] {name!r} has an unsupported close key — delete the key")
        provider_repo = (provider, repo)
        if provider_repo in seen_provider_repo:
            # Two names for one (provider, repo) would let the same item be ingested twice
            # under two identities — this is what holds pointer identity uniqueness up.
            raise ConfigError(f"duplicate [[work_source]] (provider, repo) {provider_repo!r} across two names")
        seen_provider_repo.add(provider_repo)
        if provider not in KNOWN_WORK_SOURCE_PROVIDERS:
            raise ConfigError(
                f"[[work_source]] {name!r} has unknown provider {provider!r} "
                f"(known: {sorted(KNOWN_WORK_SOURCE_PROVIDERS)})"
            )
        annotate = entry.get("annotate", False)
        if not isinstance(annotate, bool):
            # Pinned: `tests/unit/test_config.py::test_work_source_annotate_non_bool_raises_naming_the_source`.
            raise ConfigError(f"[[work_source]] {name!r} has annotate={annotate!r}, must be a boolean")
        api_base = str(entry.get("api_base")) if entry.get("api_base") else None
        web_base = str(entry.get("web_base")) if entry.get("web_base") else None
        sources.append(
            WorkSourceConfig(
                name=name,
                provider=provider,
                repo=repo,
                token_env=token_env,
                annotate=annotate,
                api_base=api_base,
                web_base=web_base,
            )
        )
    return tuple(sources)


def read_legacy_keys(config_path: Path, environ: Mapping[str, str], *, strict: bool) -> LegacyKeys:
    """The legacy keys ``config_path`` and ``environ`` still carry, read strictly when ``strict``; a malformed block
    raises :class:`ConfigError`."""
    raw = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
    return legacy_keys_from_document(config_path, raw, environ, strict=strict)


def legacy_keys_from_document(
    config_path: Path, document: Mapping[str, object], environ: Mapping[str, str], *, strict: bool
) -> LegacyKeys:
    """Project legacy keys from the document and environment captured by a caller."""
    sources = _work_sources(ConfigView.root(HUB_REGISTRY, document, strict=strict))
    named = [*LEGACY_FORGE_VARIABLES, *(source.token_env for source in sources)]
    variables = tuple(dict.fromkeys(name for name in named if legacy_variable_value(name, environ) is not None))
    return LegacyKeys(config_path=config_path, sources=sources, variables=variables)


#: Each forge variable under its Winter name, by the legacy name the import records it under.
_FORGE_SETTINGS: Final = {
    pair.legacy: pair for pair in (HUB_FORGE_URL, HUB_FORGE_OWNER, HUB_FORGE_BASE_BRANCH, HUB_FORGE_TOKEN)
}


def legacy_variable_value(name: str, environ: Mapping[str, str]) -> str | None:
    """The value of a legacy key's variable: a forge variable under either of its names, refused as a
    :class:`ConfigError` when the two disagree."""
    pair = _FORGE_SETTINGS.get(name)
    if pair is None:
        return environ.get(name)
    try:
        return pair.read(environ)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc


@domain_model
@dataclass(frozen=True)
class OAuthProviderConfig:
    """One configured OAuth login provider. ``client_secret_env``
    names the environment variable carrying the secret, never the secret itself.
    ``api_base`` overrides the provider's default host — ``github`` type only, an
    ``oidc`` provider's ``issuer`` already naming its own. ``emails_authoritative`` lets an
    ``oidc`` provider's verified email accept an invitation, claim ``auth.superuser`` and link
    a first sign-in to the user holding that address; without it the provider signs in only
    identities already linked to a user. ``None`` means the entry did not set it; a ``github``
    entry's handling is ``GithubEntry.provider`` in `src/winter_fleet/hub/auth/oauth/internal/factory.py`."""

    name: str
    type: str
    display_name: str
    client_id: str
    client_secret_env: str
    issuer: str | None = None
    api_base: str | None = None
    emails_authoritative: bool | None = None

    @classmethod
    def providers(cls, oauth: ConfigView) -> tuple[OAuthProviderConfig, ...]:
        """Structurally validate and project ``[[auth.oauth.provider]]`` entries — the required
        keys, and ``emails_authoritative`` as a boolean when set; ``type``/``issuer`` and the keys only
        one type takes are validated by whichever consumer first uses a provider."""
        raw_providers = as_list(oauth.get("provider", []))
        if raw_providers is None:
            return ()
        providers: list[OAuthProviderConfig] = []
        seen_names: set[str] = set()
        for raw_entry in raw_providers:
            if as_table(raw_entry) is None:
                raise ConfigError(f"[[auth.oauth.provider]] entry must be a table, got {raw_entry!r}")
            entry = oauth.element("provider", raw_entry)
            missing = [key for key in _REQUIRED_OAUTH_PROVIDER_KEYS if key not in entry]
            if missing:
                raise ConfigError(f"[[auth.oauth.provider]] entry is missing required key(s) {missing}: {raw_entry!r}")
            name = str(entry.get("name"))
            if name in seen_names:
                raise ConfigError(f"duplicate [[auth.oauth.provider]] name {name!r}")
            seen_names.add(name)
            issuer_raw = entry.get("issuer")
            api_base_raw = entry.get("api_base")
            emails_authoritative = entry.get("emails_authoritative")
            if emails_authoritative is not None and not isinstance(emails_authoritative, bool):
                raise ConfigError(
                    f"[[auth.oauth.provider]] {name!r} has emails_authoritative={emails_authoritative!r}, "
                    "must be a boolean"
                )
            providers.append(
                cls(
                    name=name,
                    type=str(entry.get("type")),
                    display_name=str(entry.get("display_name")),
                    client_id=str(entry.get("client_id")),
                    client_secret_env=str(entry.get("client_secret_env")),
                    issuer=str(issuer_raw) if issuer_raw else None,
                    api_base=str(api_base_raw) if api_base_raw else None,
                    emails_authoritative=emails_authoritative,
                )
            )
        return tuple(providers)


@domain_model
@dataclass(frozen=True)
class LoginThrottleConfig:
    """Resolved ``[auth.login_throttle]`` — the per-client-address token bucket on the provider-login routes.

    The defaults are the throttle's own; ``enabled = false`` builds no throttle at all."""

    enabled: bool = True
    capacity: int = DEFAULT_CAPACITY
    refill_seconds: float = DEFAULT_REFILL_SECONDS

    @classmethod
    def of(cls, throttle: ConfigView) -> LoginThrottleConfig:
        enabled = throttle.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"auth.login_throttle.enabled must be a boolean, got {enabled!r}")
        capacity = throttle.get("capacity", DEFAULT_CAPACITY)
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
            raise ConfigError(f"auth.login_throttle.capacity must be a positive integer, got {capacity!r}")
        refill = throttle.get("refill_seconds", DEFAULT_REFILL_SECONDS)
        if isinstance(refill, bool) or not isinstance(refill, (int, float)) or refill <= 0:
            raise ConfigError(f"auth.login_throttle.refill_seconds must be a positive number, got {refill!r}")
        return cls(enabled=enabled, capacity=capacity, refill_seconds=refill)


@domain_model
@dataclass(frozen=True)
class AuthConfig:
    """Resolved ``[auth]`` config — the human-auth rollout knob.

    ``mode`` defaults to :data:`AUTH_MODE_NONE`; ``superuser`` is a nullable email."""

    mode: str = AUTH_MODE_NONE
    superuser: str | None = None
    oauth_providers: tuple[OAuthProviderConfig, ...] = ()
    login_throttle: LoginThrottleConfig = LoginThrottleConfig()
    #: How long a sign-in session stays valid with no activity, in seconds.
    session_idle_seconds: int = DEFAULT_SESSION_IDLE_SECONDS
    #: The cap on a sign-in session's lifetime regardless of activity, in seconds.
    session_max_age_seconds: int = DEFAULT_SESSION_MAX_AGE_SECONDS

    @classmethod
    def of(cls, auth: ConfigView) -> AuthConfig:
        mode = str(auth.get("mode", AUTH_MODE_NONE))
        if mode not in _KNOWN_AUTH_MODES:
            raise ConfigError(f"auth.mode must be one of {sorted(_KNOWN_AUTH_MODES)}, got {mode!r}")
        superuser_raw = auth.get("superuser")
        return cls(
            mode=mode,
            superuser=str(superuser_raw) if superuser_raw else None,
            oauth_providers=OAuthProviderConfig.providers(auth.table("oauth")),
            login_throttle=LoginThrottleConfig.of(auth.table("login_throttle")),
            session_idle_seconds=_session_seconds(auth, "session_idle_seconds", DEFAULT_SESSION_IDLE_SECONDS),
            session_max_age_seconds=_session_seconds(auth, "session_max_age_seconds", DEFAULT_SESSION_MAX_AGE_SECONDS),
        )

    @property
    def session_idle(self) -> timedelta:
        """How long a sign-in session stays valid with no activity."""
        return timedelta(seconds=self.session_idle_seconds)

    @property
    def session_max_age(self) -> timedelta:
        """The cap on a sign-in session's lifetime regardless of activity."""
        return timedelta(seconds=self.session_max_age_seconds)


def _session_seconds(auth: ConfigView, key: str, default: int) -> int:
    value = auth.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"auth.{key} must be a positive integer number of seconds, got {value!r}")
    if value > _MAX_TIMEDELTA_SECONDS:
        raise ConfigError(f"auth.{key} must be at most {_MAX_TIMEDELTA_SECONDS} seconds, got {value!r}")
    return value


@domain_model
@dataclass(frozen=True)
class TranscriptCapsConfig:
    """Resolved ``[transcripts]`` config — the ingest lane's three byte
    ceilings as OVERRIDES. ``None`` means "whatever the domain's default is", so this layer
    never restates a number the domain already owns (``bzh:one-prose-home``)."""

    record_max_bytes: int | None = None
    chunk_budget_max_bytes: int | None = None
    runner_daily_rate_max_bytes: int | None = None

    @classmethod
    def of(cls, transcripts: ConfigView) -> TranscriptCapsConfig:
        return cls(
            record_max_bytes=cls._bytes(transcripts, "record_max_bytes"),
            chunk_budget_max_bytes=cls._bytes(transcripts, "chunk_budget_max_bytes"),
            runner_daily_rate_max_bytes=cls._bytes(transcripts, "runner_daily_rate_max_bytes"),
        )

    def transcript_caps(self) -> TranscriptCaps:
        """The ceilings the ingest lane adjudicates against: each override, else the domain's own default."""
        defaults = TranscriptCaps()
        return TranscriptCaps(
            record_max_bytes=self.record_max_bytes or defaults.record_max_bytes,
            chunk_budget_max_bytes=self.chunk_budget_max_bytes or defaults.chunk_budget_max_bytes,
            runner_daily_rate_max_bytes=self.runner_daily_rate_max_bytes or defaults.runner_daily_rate_max_bytes,
        )

    @staticmethod
    def _bytes(raw: ConfigView, key: str) -> int | None:
        value = raw.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"transcripts.{key} must be an integer number of bytes, got {value!r}")
        if value <= 0:
            # Zero would reject every record while reading as "unset" to an operator
            # skimming the file; there is no "disable the lane" meaning for a cap.
            raise ConfigError(f"transcripts.{key} must be positive, got {value!r}")
        return value


@domain_model
@dataclass(frozen=True)
class NodeDefaultsConfig:
    """Resolved ``[node_defaults]`` — what a hub node falls back to where its graph authored no value of its own."""

    bounce_cap: int = DEFAULT_NODE_BOUNCE_CAP
    poll_interval_seconds: int = DEFAULT_NODE_POLL_INTERVAL_SECONDS
    poll_timeout_seconds: int = DEFAULT_NODE_POLL_TIMEOUT_SECONDS
    stuck_after: int = DEFAULT_NODE_STUCK_TURNS
    park_poll_floor_seconds: int = DEFAULT_NODE_PARK_FLOOR_SECONDS
    ci_reruns: int = DEFAULT_NODE_CI_RERUNS

    @classmethod
    def of(cls, raw: ConfigView) -> NodeDefaultsConfig:
        return cls(
            bounce_cap=cls._positive(raw, "bounce_cap", DEFAULT_NODE_BOUNCE_CAP),
            poll_interval_seconds=cls._seconds(raw, "poll_interval_seconds", DEFAULT_NODE_POLL_INTERVAL_SECONDS),
            poll_timeout_seconds=cls._seconds(raw, "poll_timeout_seconds", DEFAULT_NODE_POLL_TIMEOUT_SECONDS),
            stuck_after=cls._positive(raw, "stuck_after", DEFAULT_NODE_STUCK_TURNS),
            park_poll_floor_seconds=cls._seconds(raw, "park_poll_floor_seconds", DEFAULT_NODE_PARK_FLOOR_SECONDS),
            ci_reruns=cls._count(raw, "ci_reruns", DEFAULT_NODE_CI_RERUNS),
        )

    def node_defaults(self, *, action_pass_seconds: float) -> HubNodeDefaults:
        """The fallbacks a node's unauthored values resolve to; a bound past ``timedelta``'s range is held at it."""
        return HubNodeDefaults(
            bounce_cap=self.bounce_cap,
            poll_interval=timedelta(seconds=self.poll_interval_seconds),
            poll_timeout=timedelta(seconds=self.poll_timeout_seconds),
            stuck_after=self.stuck_after,
            park_poll_floor=timedelta(seconds=self.park_poll_floor_seconds),
            action_timeout=timedelta(seconds=min(action_pass_seconds, _MAX_TIMEDELTA_SECONDS)),
            ci_reruns=self.ci_reruns,
        )

    @staticmethod
    def _positive(raw: ConfigView, key: str, default: int) -> int:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"node_defaults.{key} must be a positive integer, got {value!r}")
        return value

    @staticmethod
    def _count(raw: ConfigView, key: str, default: int) -> int:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConfigError(f"node_defaults.{key} must be a non-negative integer, got {value!r}")
        return value

    @staticmethod
    def _seconds(raw: ConfigView, key: str, default: int) -> int:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"node_defaults.{key} must be a positive integer number of seconds, got {value!r}")
        if value > _MAX_TIMEDELTA_SECONDS:
            raise ConfigError(f"node_defaults.{key} must be at most {_MAX_TIMEDELTA_SECONDS} seconds, got {value!r}")
        return value


EGRESS_FORMATS = ("ndjson", "parquet")
#: What leaves as a ``file_read`` event's subject.
EGRESS_FILE_PATHS = ("relative", "hashed", "absolute", "omit")
#: Which extractor versions' derivations the ``events`` dataset writes.
EGRESS_EXTRACTOR_VERSIONS = ("current", "all")


def parse_sweep_modes(raw_sweeps: ConfigView) -> SweepModes:
    """``[sweeps.<name>] mode`` for every sweep, each ``timed`` when unset; any other value than ``timed`` or
    ``stepped`` raises :class:`ConfigError` naming its key."""
    modes: dict[SweepName, SweepMode] = {}
    for name in SweepName:
        value = raw_sweeps.table(name).get("mode", SweepMode.TIMED.value)
        if not isinstance(value, str) or value not in set(SweepMode):
            raise ConfigError(f"sweeps.{name}.mode must be one of {[str(mode) for mode in SweepMode]}, got {value!r}")
        modes[name] = SweepMode(value)
    return SweepModes(modes)


def parse_egress_config(raw_egress: ConfigView) -> EgressConfig:
    defaults = EgressConfig()
    return EgressConfig(
        directory=_egress_directory(raw_egress),
        format=_egress_format(raw_egress, defaults.format),
        datasets=_egress_datasets(raw_egress, defaults.datasets),
        sweep_seconds=_egress_integer(raw_egress, "sweep_seconds", defaults.sweep_seconds, minimum=1),
        settle_seconds=_egress_integer(raw_egress, "settle_seconds", defaults.settle_seconds, minimum=0),
        batch_limit=_egress_integer(raw_egress, "batch_limit", defaults.batch_limit, minimum=1),
        max_rows_per_file=_egress_integer(raw_egress, "max_rows_per_file", defaults.max_rows_per_file, minimum=1),
        min_free_bytes=_egress_integer(raw_egress, "min_free_bytes", defaults.min_free_bytes, minimum=0),
        backfill_max_window=_egress_integer(raw_egress, "backfill_max_window", defaults.backfill_max_window, minimum=1),
        file_paths=_egress_file_paths(raw_egress, defaults.file_paths),
        path_key_env=_egress_path_key_env(raw_egress, defaults.path_key_env),
        extractor_versions=_egress_extractor_versions(raw_egress, defaults.extractor_versions),
    )


def _egress_directory(raw: ConfigView) -> Path | None:
    value = raw.get("directory")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"egress.directory must be a non-empty path, got {value!r}")
    return Path(value).expanduser()


def _egress_format(raw: ConfigView, default: Literal["ndjson", "parquet"]) -> Literal["ndjson", "parquet"]:
    value = raw.get("format", default)
    if value == "ndjson":
        return "ndjson"
    if value == "parquet":
        return "parquet"
    raise ConfigError(f"egress.format must be one of {', '.join(EGRESS_FORMATS)}, got {value!r}")


def _egress_file_paths(
    raw: ConfigView, default: Literal["relative", "hashed", "absolute", "omit"]
) -> Literal["relative", "hashed", "absolute", "omit"]:
    value = raw.get("file_paths", default)
    if value == "relative":
        return "relative"
    if value == "hashed":
        return "hashed"
    if value == "absolute":
        return "absolute"
    if value == "omit":
        return "omit"
    raise ConfigError(f"egress.file_paths must be one of {', '.join(EGRESS_FILE_PATHS)}, got {value!r}")


def _egress_extractor_versions(raw: ConfigView, default: Literal["current", "all"]) -> Literal["current", "all"]:
    value = raw.get("extractor_versions", default)
    if value == "current":
        return "current"
    if value == "all":
        return "all"
    raise ConfigError(f"egress.extractor_versions must be one of {', '.join(EGRESS_EXTRACTOR_VERSIONS)}, got {value!r}")


def _egress_path_key_env(raw: ConfigView, default: str) -> str:
    value = raw.get("path_key_env", default)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"egress.path_key_env must be a non-empty environment variable name, got {value!r}")
    return value


def _egress_datasets(raw: ConfigView, default: tuple[str, ...]) -> tuple[str, ...]:
    value = raw.get("datasets", list(default))
    datasets = as_list(value)
    if datasets is None or not datasets or any(item not in EGRESS_DATASETS for item in datasets):
        raise ConfigError(f"egress.datasets must be a non-empty list drawn from {list(EGRESS_DATASETS)}, got {value!r}")
    # Pass order, not file order: steps first, once each.
    return tuple(name for name in EGRESS_DATASETS if name in datasets)


def _egress_integer(raw: ConfigView, key: str, default: int, *, minimum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"egress.{key} must be an integer, got {value!r}")
    if value < minimum:
        bound = "non-negative" if minimum == 0 else "positive"
        raise ConfigError(f"egress.{key} must be {bound}, got {value!r}")
    return value


def _positive_seconds(raw: ConfigView, key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{raw.join(key)} must be a positive integer number of seconds, got {value!r}")
    return value


def _threshold_seconds(raw: ConfigView, key: str, default: int) -> int:
    value = _positive_seconds(raw, key, default)
    if value > _MAX_TIMEDELTA_SECONDS:
        raise ConfigError(f"{key} must be at most {_MAX_TIMEDELTA_SECONDS} seconds, got {value!r}")
    return value


def json_literal(value: object) -> str:
    """``value`` as a TOML-valid literal: JSON-encoded, a tuple as an array."""
    return json.dumps(list(cast("tuple[object, ...]", value)) if isinstance(value, tuple) else value)


def render_egress_toml(egress: EgressConfig) -> list[str]:
    """The ``[egress]`` block. ``directory`` is the switch and has no default; every other key is rendered
    commented out at its default, live once overridden."""
    defaults = EgressConfig()
    lines = [
        "\n# Fact egress: write closed steps, usage and transcript events as immutable files an analytics\n"
        "# tool can load. Off until `directory` is set. format is ndjson or parquet (parquet needs the\n"
        "# winter-fleet[egress] extra); datasets draws from steps, invocations and events. Seconds, except\n"
        "# batch_limit and max_rows_per_file (rows) and min_free_bytes. file_paths decides what a file\n"
        "# read's path leaves as (relative, hashed, absolute or omit); path_key_env names the\n"
        "# environment variable holding the key for hashed paths. extractor_versions is current or\n"
        "# all: which extractor versions' events are written. Uncomment to override.\n",
        "[egress]\n",
        '# directory = "/var/lib/blizzard/egress"\n'
        if egress.directory is None
        else f"directory = {json.dumps(str(egress.directory))}\n",
    ]
    for key in _EGRESS_KEYS:
        value: object = getattr(egress, key)
        lines.append(default_line(key, json_literal(value), at_default=value == getattr(defaults, key)))
    return lines


_EGRESS_KEYS = (
    "format",
    "datasets",
    "sweep_seconds",
    "settle_seconds",
    "batch_limit",
    "max_rows_per_file",
    "min_free_bytes",
    "backfill_max_window",
    "file_paths",
    "path_key_env",
    "extractor_versions",
)


def _without_credentials(url: str | None) -> str | None:
    if url is None:
        return None
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


@domain_model
@dataclass(frozen=True)
class HubConfig:
    """Resolved hub runtime configuration."""

    root: Path
    db_url: str
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    route_token_mode: str = ROUTE_TOKEN_WARN
    produces_mode: str = PRODUCES_WARN
    #: Fleet-wide default for re-pinning a chunk to its graph name's newest mint.
    follow_latest: bool = DEFAULT_FOLLOW_LATEST
    #: Forge-status sweep cadence in seconds; consulted only when a source annotates.
    annotation_interval_seconds: int = DEFAULT_ANNOTATION_INTERVAL_SECONDS
    #: A hub action pass's bound in seconds: an overrun is cancelled at its next `await`.
    action_pass_seconds: float = DEFAULT_ACTION_PASS_SECONDS
    #: Delivery driver idle tick interval, in seconds.
    delivery_tick_seconds: float = DEFAULT_DELIVERY_INTERVAL_SECONDS
    #: How long since a runner's, or a host's, last contact it still reads online, in seconds.
    runner_offline_after_seconds: int = DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS
    #: How old a runner's or a host's subscription usage reading may grow before it reads stale, in seconds.
    runner_usage_stale_after_seconds: int = DEFAULT_RUNNER_USAGE_STALE_AFTER_SECONDS
    #: Instance-level forge-write posture for closing — false declines every
    #: configured source's closer (never the built-in hub source's, which writes no forge)
    #: so a non-canonical hub can't close real items; true (the default) is unconditional, so a
    #: non-canonical hub must opt out explicitly against live forge writes.
    close_forge_writes_enabled: bool = DEFAULT_CLOSE_FORGE_WRITES_ENABLED
    auth: AuthConfig = field(default_factory=AuthConfig)
    #: Transcript ingest cap overrides; every field None = the domain defaults.
    transcripts: TranscriptCapsConfig = field(default_factory=TranscriptCapsConfig)
    #: The fallbacks a hub node's unauthored values resolve to.
    node_defaults: NodeDefaultsConfig = field(default_factory=NodeDefaultsConfig)
    #: Fleet-trace sweep knobs; every field at its default when ``[tracing]`` is absent.
    tracing: TracingConfig = field(default_factory=TracingConfig)
    #: Fact-egress export; no sweep runs unless ``[egress] directory`` is set.
    egress: EgressConfig = field(default_factory=EgressConfig)
    #: Each sweep's ``[sweeps.<name>] mode``; every sweep is timed when ``[sweeps]`` is absent.
    sweeps: SweepModes = field(default_factory=SweepModes)
    sweep_intervals: Mapping[SweepName, int] = field(default_factory=lambda: DEFAULT_SWEEP_INTERVALS)
    #: Reverse-proxy trust set — addresses or CIDRs whose forwarded headers are honored.
    trusted_proxies: tuple[str, ...] = ()
    #: Absolute ``http(s)`` board origin; ``None`` omits every board link.
    public_url: str | None = None
    #: The ``[flags]`` overrides — flag name to on or off; matched to the registry at composition, not here.
    flags: Mapping[str, bool] = field(default_factory=lambda: {})
    #: The ``[flags]`` as the load resolved them, applied by composition; ``None`` for a config built in code.
    flag_resolution: FlagResolution | None = None
    #: The guarded keys the file carried while their flag was off.
    held_keys: tuple[HeldKey, ...] = ()
    #: The flag registry the load resolved against; one built in code knows no flags unless given one.
    flag_registry: FlagRegistry = field(default_factory=FlagRegistry)
    #: Whether the load read the file strictly, which later reads of it in the same process repeat.
    strict: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "sweep_intervals", MappingProxyType(dict(self.sweep_intervals)))

    @staticmethod
    def parse_public_url(value: object) -> str | None:
        """``public_url`` validated — absent stays ``None``; anything but an absolute
        ``http(s)`` URL is a :class:`ConfigError`."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ConfigError(f"public_url must be a string, got {value!r}")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ConfigError(f"public_url must be an absolute http(s) URL, got {value!r}")
        return value.rstrip("/")

    @property
    def public_address(self) -> str | None:
        """``public_url`` without any user name or password it carries, for showing to a signed-in person."""
        return _without_credentials(self.public_url)

    @property
    def config_path(self) -> Path:
        return config_path(self.root)

    @property
    def data_dir(self) -> Path:
        return self.root / DATA_DIRNAME

    @staticmethod
    def default_db_url(root: Path) -> str:
        return f"sqlite:///{(root / DATA_DIRNAME / STORE_FILENAME).resolve()}"

    @staticmethod
    def decode_text(text: str, *, what: str) -> dict[str, object]:
        """Decode hub TOML, naming the document or value when it is malformed."""
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{what} is not valid TOML: {exc}") from exc

    @staticmethod
    def read_document(root: Path) -> dict[str, object]:
        """Decode the runtime file once, refusing an uninitialized root."""
        root = root.resolve()
        path = config_path(root)
        if not path.exists():
            raise ConfigError(f"{root} is not an initialized hub runtime (run `winter-fleet hub init {root}`)")
        return HubConfig.decode_text(path.read_text(), what=str(path))

    @classmethod
    def scaffold(cls, root: Path, *, environ: Mapping[str, str] | None = None) -> HubConfig:
        """The default config for a fresh runtime root (used by ``init``)."""
        env = Env() if environ is None else Env(environ)
        return cls(
            root=root,
            db_url=env.text(HUB_DB_URL, cls.default_db_url(root)),
            host=env.text(HUB_HOST, DEFAULT_HOST),
            port=env.port(DEFAULT_PORT),
        )

    def _transcript_cap_lines(self) -> list[str]:
        """The ``[transcripts]`` block. Every cap is rendered — commented out at its default,
        live once overridden — so the file always shows an operator what the ceilings ARE
        without them having to find the constants. Values come from the domain's own
        defaults, never restated here."""
        defaults = TranscriptCaps()
        caps = (
            ("record_max_bytes", self.transcripts.record_max_bytes, defaults.record_max_bytes),
            ("chunk_budget_max_bytes", self.transcripts.chunk_budget_max_bytes, defaults.chunk_budget_max_bytes),
            (
                "runner_daily_rate_max_bytes",
                self.transcripts.runner_daily_rate_max_bytes,
                defaults.runner_daily_rate_max_bytes,
            ),
        )
        lines = [
            "\n# Transcript ingest ceilings, in bytes. Each is shown at its\n"
            "# default; uncomment to override. Widen these for a backfill window — a\n"
            "# `winter-fleet runner transcript reship` spends the per-chunk budget a SECOND time —\n"
            "# then restore them. `record_max_bytes` must stay at or ABOVE the runner's own\n"
            "# per-record cap: a record over this one loses its turns whole, where the runner's\n"
            "# cap merely shrinks it.\n",
            "[transcripts]\n",
        ]
        lines += [
            default_line(key, str(default if value is None else value), at_default=value is None)
            for key, value, default in caps
        ]
        return lines

    def _node_default_lines(self) -> list[str]:
        """The ``[node_defaults]`` block, every fallback rendered live."""
        node = self.node_defaults
        return [
            "\n# What a hub node falls back to where its graph authored no value of its own; a\n"
            "# node's own bounce_cap, poll_interval, poll_timeout, stuck_after,\n"
            "# park_poll_floor_seconds or ci_reruns still wins.\n"
            "# bounce_cap: kick-backs before the chunk escalates. poll_interval_seconds and\n"
            "# poll_timeout_seconds: how often a pending hub command node is polled, and for how\n"
            "# long before its final pass. stuck_after: cut-off turns in a row that escalate a\n"
            "# visit. park_poll_floor_seconds: the least interval a visit parked awaiting merge\n"
            "# is polled at. ci_reruns: how many times landing reruns a failed check inherited\n"
            "# from the base on one head; 0 turns reruns off.\n",
            "[node_defaults]\n",
            f"bounce_cap = {node.bounce_cap}\n",
            f"poll_interval_seconds = {node.poll_interval_seconds}\n",
            f"poll_timeout_seconds = {node.poll_timeout_seconds}\n",
            f"stuck_after = {node.stuck_after}\n",
            f"park_poll_floor_seconds = {node.park_poll_floor_seconds}\n",
            f"ci_reruns = {node.ci_reruns}\n",
        ]

    def to_toml(self) -> str:
        lines = ["# Winter Fleet hub runtime configuration (winter-fleet hub init)\n"]
        if self.db_url != self.default_db_url(self.root):
            # The default is omitted rather than serialized absolute: `load`
            # re-derives it, so a copied runtime root stays self-contained.
            lines.append(f'db_url = "{self.db_url}"\n')
        lines += [
            f'host = "{self.host}"\n',
            f"port = {self.port}\n",
            f'route_token_mode = "{self.route_token_mode}"\n',
            f'produces_mode = "{self.produces_mode}"\n',
            "\n# Follow-latest: when true, a chunk re-pins to the newest enabled\n"
            "# mint of its own graph's NAME at its next transition, so a workflow edit reaches\n"
            "# in-flight work without migrating each chunk by hand. A graph's own follow_latest\n"
            "# overrides this; false (the default) keeps every chunk on the mint it started on.\n",
            f"follow_latest = {str(self.follow_latest).lower()}\n",
            "\n# Forge-status sweep cadence, in seconds. Only consulted when at\n"
            "# least one work source sets annotate = true; a hub with none starts\n"
            "# no sweep loop regardless of this value.\n",
            f"annotation_interval_seconds = {self.annotation_interval_seconds}\n",
            "\n# A hub action pass's bound, in seconds. A pass that overruns it is cancelled\n"
            "# at its next wait and answers pending (or failure, for an action that cannot\n"
            "# wait); the hub lets go of one stuck past it thirty seconds later. A node's own\n"
            "# action_timeout_seconds wins.\n",
            f"action_pass_seconds = {self.action_pass_seconds}\n",
            "\n# Runner offline cutoff, in seconds: a runner, or a host, reads online while the\n"
            "# hub last heard from it within this long, and offline past it. A contact after\n"
            "# the cutoff is a reconnect.\n",
            f"runner_offline_after_seconds = {self.runner_offline_after_seconds}\n",
            "\n# Usage staleness threshold, in seconds: a runner's or a host's subscription usage\n"
            "# reading older than this reads stale. Keep it above the runner's sample interval.\n",
            f"runner_usage_stale_after_seconds = {self.runner_usage_stale_after_seconds}\n",
            "\n# Forge-write posture for closing delivered work items. true (the\n"
            "# default) closes through every configured work source; set false on a\n"
            "# non-canonical hub — dev, staging, or a restored snapshot — so it never writes to\n"
            "# a live forge repo. The built-in hub source is unaffected: it writes no forge.\n",
            f"close_forge_writes_enabled = {str(self.close_forge_writes_enabled).lower()}\n",
            "\n# Reverse-proxy trust set: proxy IPs/CIDRs whose forwarded\n"
            "# X-Forwarded-Proto/-For headers are honored (cookie Secure flag, login-throttle\n"
            "# key, auth-fact actor IP). Empty = ignore those headers from every peer.\n",
            f"trusted_proxies = [{', '.join(f'"{p}"' for p in self.trusted_proxies)}]\n",
            "\n# The absolute http(s) origin this hub's board is publicly reached at. When\n"
            "# set, a delivered PR's body links its chunk's board page; unset, every board\n"
            "# link is omitted. Never the bind address — a hosted hub is reached through a proxy.\n",
            f'public_url = "{self.public_url}"\n'
            if self.public_url
            else '# public_url = "https://blizzard.example.com"\n',
            *self._transcript_cap_lines(),
            *self._node_default_lines(),
            *self.tracing.to_toml(unit="closed steps"),
            *render_egress_toml(self.egress),
        ]
        lines.append("\n[auth]\n")
        lines.append(f'mode = "{self.auth.mode}"\n')
        if self.auth.superuser is not None:
            lines.append(f'superuser = "{self.auth.superuser}"\n')
        if not self.auth.oauth_providers:
            lines.append(_AUTH_OAUTH_PROVIDER_EXAMPLE_COMMENT)
        for provider in self.auth.oauth_providers:
            lines.append("\n[[auth.oauth.provider]]\n")
            lines.append(f'name = "{provider.name}"\n')
            lines.append(f'type = "{provider.type}"\n')
            lines.append(f'display_name = "{provider.display_name}"\n')
            lines.append(f'client_id = "{provider.client_id}"\n')
            lines.append(f'client_secret_env = "{provider.client_secret_env}"\n')
            if provider.issuer is not None:
                lines.append(f'issuer = "{provider.issuer}"\n')
            if provider.api_base is not None:
                lines.append(f'api_base = "{provider.api_base}"\n')
            if provider.emails_authoritative:
                lines.append("emails_authoritative = true\n")
        return "".join(lines)

    @classmethod
    def load(
        cls,
        root: Path,
        *,
        host: str | None = None,
        port: int | None = None,
        allow_external_db: bool = False,
        flag_registry: FlagRegistry,
        strict: bool,
        key_registry: ConfigRegistry | None = None,
        document: Mapping[str, object] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> HubConfig:
        """Read a runtime root's config file, strictly when ``strict``; overlay CLI host/port when given.

        ``db_url``/``host``/``port`` each resolve **CLI flag > environment > toml >
        default** (no CLI flag exists for ``db_url``). The resolved ``db_url`` is guarded
        against naming a sqlite path outside ``root``; ``allow_external_db`` opts out."""
        root = root.resolve()
        path = config_path(root)
        if not path.exists():
            raise ConfigError(f"{root} is not an initialized hub runtime (run `winter-fleet hub init {root}`)")
        try:
            return cls._read(
                root,
                path,
                host,
                port,
                allow_external_db,
                flag_registry,
                strict,
                key_registry or HUB_REGISTRY,
                document,
                environ,
            )
        except InvalidConfigValue as exc:
            raise ConfigError(str(exc)) from exc

    @classmethod
    def _read(
        cls,
        root: Path,
        path: Path,
        host: str | None,
        port: int | None,
        allow_external_db: bool,
        flag_registry: FlagRegistry,
        strict: bool,
        key_registry: ConfigRegistry,
        document: Mapping[str, object] | None,
        environ: Mapping[str, str] | None,
    ) -> HubConfig:
        document = tomllib.loads(path.read_text()) if document is None else document
        return cls.resolve_document(
            root,
            document,
            host=host,
            port=port,
            allow_external_db=allow_external_db,
            flag_registry=flag_registry,
            strict=strict,
            key_registry=key_registry,
            env=Env(dict(os.environ if environ is None else environ)),
        )

    @classmethod
    def resolve_document(
        cls,
        root: Path,
        document: Mapping[str, object],
        *,
        host: str | None,
        port: int | None,
        allow_external_db: bool,
        flag_registry: FlagRegistry,
        strict: bool,
        key_registry: ConfigRegistry,
        env: Env,
    ) -> HubConfig:
        """Resolve a decoded document using the supplied boot-time environment and overrides."""
        path = config_path(root)
        raw, resolution = resolve_for_keys(
            ConfigView.root(key_registry, document, strict=strict), "hub", flag_registry, ConfigError
        )
        route_token_mode = str(raw.get("route_token_mode", ROUTE_TOKEN_WARN))
        if route_token_mode not in _KNOWN_ROUTE_TOKEN_MODES:
            raise ConfigError(
                f"route_token_mode must be one of {sorted(_KNOWN_ROUTE_TOKEN_MODES)}, got {route_token_mode!r}"
            )
        produces_mode = str(raw.get("produces_mode", PRODUCES_WARN))
        if produces_mode not in _KNOWN_PRODUCES_MODES:
            raise ConfigError(f"produces_mode must be one of {sorted(_KNOWN_PRODUCES_MODES)}, got {produces_mode!r}")
        follow_latest = raw.get("follow_latest", DEFAULT_FOLLOW_LATEST)
        if not isinstance(follow_latest, bool):
            # Pinned: `tests/unit/test_config.py::test_follow_latest_non_boolean_raises`.
            raise ConfigError(f"follow_latest must be a boolean, got {follow_latest!r}")
        close_forge_writes_enabled = raw.get("close_forge_writes_enabled", DEFAULT_CLOSE_FORGE_WRITES_ENABLED)
        if not isinstance(close_forge_writes_enabled, bool):
            raise ConfigError(f"close_forge_writes_enabled must be a boolean, got {close_forge_writes_enabled!r}")
        if RENAMED_WORK_SOURCE_KEY in raw:
            raise ConfigError(
                f"[[{RENAMED_WORK_SOURCE_KEY}]] is now [[work_source]] — rename the block(s) in "
                f"{path}. Leaving the old key would configure zero external work sources: "
                "every board label for a pointer outside the built-in `hub` source would render null."
            )
        tracing_table = raw.table("tracing")
        runner_only = [key for key in RUNNER_ONLY_TRACING_KEYS if key in tracing_table]
        if runner_only:
            homes = [_replaced_by(raw.registry, f"tracing.{key}") for key in runner_only]
            raise ConfigError(
                f"[tracing] {', '.join(runner_only)} in {path} belong{'s' if len(runner_only) == 1 else ''} to the "
                f"runner — the hub reads none of them; delete them here, or set {', '.join(homes)}."
            )
        toml_port = int(raw.get("port", DEFAULT_PORT))
        db_url = env.text(HUB_DB_URL) or str(raw.get("db_url") or cls.default_db_url(root))
        if not allow_external_db:
            StoreUrl(db_url).confine(root)
        delivery_tick = raw.get("delivery_tick_seconds", DEFAULT_DELIVERY_INTERVAL_SECONDS)
        if (
            isinstance(delivery_tick, bool)
            or not isinstance(delivery_tick, (int, float))
            or not math.isfinite(delivery_tick)
            or delivery_tick <= 0
        ):
            raise ConfigError(
                f"delivery_tick_seconds must be a positive finite number of seconds, got {delivery_tick!r}"
            )
        return cls(
            root=root,
            db_url=db_url,
            host=host or env.text(HUB_HOST) or str(raw.get("host", DEFAULT_HOST)),
            port=port if port is not None else env.port(toml_port),
            route_token_mode=route_token_mode,
            produces_mode=produces_mode,
            follow_latest=follow_latest,
            annotation_interval_seconds=_positive_seconds(
                raw, "annotation_interval_seconds", DEFAULT_ANNOTATION_INTERVAL_SECONDS
            ),
            action_pass_seconds=_positive_seconds(raw, "action_pass_seconds", DEFAULT_ACTION_PASS_SECONDS),
            delivery_tick_seconds=float(delivery_tick),
            runner_offline_after_seconds=_threshold_seconds(
                raw, "runner_offline_after_seconds", DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS
            ),
            runner_usage_stale_after_seconds=_threshold_seconds(
                raw, "runner_usage_stale_after_seconds", DEFAULT_RUNNER_USAGE_STALE_AFTER_SECONDS
            ),
            close_forge_writes_enabled=close_forge_writes_enabled,
            auth=AuthConfig.of(raw.table("auth")),
            transcripts=TranscriptCapsConfig.of(raw.table("transcripts")),
            node_defaults=NodeDefaultsConfig.of(raw.table("node_defaults")),
            tracing=TracingConfig.of(raw.table("tracing"), ConfigError),
            egress=parse_egress_config(raw.table("egress")),
            sweeps=parse_sweep_modes(raw.table("sweeps")),
            sweep_intervals={
                name: _positive_seconds(raw.table("sweeps").table(name), "interval_seconds", seconds)
                for name, seconds in DEFAULT_SWEEP_INTERVALS.items()
            },
            trusted_proxies=TrustedProxies.entries(raw.get("trusted_proxies"), ConfigError),
            public_url=cls.parse_public_url(raw.get("public_url")),
            flags=parse_overrides(raw, ConfigError),
            flag_resolution=resolution,
            held_keys=held_keys(key_registry, document, resolution.flags),
            flag_registry=flag_registry,
            strict=strict,
        )
