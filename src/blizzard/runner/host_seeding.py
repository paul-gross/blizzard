"""The hosting area's edge: seeding the host's settings record from its file; seeding a hosted runner — its token
imported, its settings seeded, and the runner projected over its stored token — and the running host's source of a
runner the store hosts."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from blizzard.foundation.config_keys import ConfigView
from blizzard.foundation.roles import collaborator, domain_model
from blizzard.foundation.runner_token_names import hub_token_variable
from blizzard.foundation.settings_record.refusals import SettingsInvalid
from blizzard.foundation.settings_record.vocabulary import Entry
from blizzard.runner.config import ENV_TICK_SECONDS, resolve_tick_seconds
from blizzard.runner.config_table import ConfigError
from blizzard.runner.host_config import (
    BuiltRunner,
    HostConfig,
    ResolvedToken,
    RunnerEntry,
    TokenSource,
)
from blizzard.runner.host_layout import HOST_CONFIG_FILENAME
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.hosting.model import HaltedRunner
from blizzard.runner.hosting.names import stored_name
from blizzard.runner.hosting.ports import IHostedRunnerSource
from blizzard.runner.hub.identity import IRunnerIdentityStore
from blizzard.runner.hub.sealed_tokens import (
    HubTokens,
    StoredToken,
    StoredTokenState,
    token_set_command,
    unreadable_token,
)
from blizzard.runner.hub.token_seed import import_hub_token
from blizzard.runner.settings.ports import IWriteHostSettings, IWriteRunnerSettings
from blizzard.runner.settings_reader import RunnerSettingsReader


class SeedRefused(Exception):
    """A seed the host refuses: its settings record cannot be seeded, or its token sealer cannot be built or
    readied, so no runner is seeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@domain_model
@dataclass(frozen=True)
class SeededHost:
    """The host configuration the seeded record and records resolve to, and the warning the seed owes."""

    config: HostConfig
    warning: str | None = None


@domain_model
@dataclass(frozen=True)
class HostSeedSource:
    """The table the host's record is seeded from, and the warning the seed owes."""

    table: Mapping[str, Any]
    warning: str | None = None


def host_seed_source(
    config: HostConfig, held: Mapping[str, Entry], keys: Sequence[str], environ: Mapping[str, str]
) -> HostSeedSource:
    """The host file's table, ``tick_seconds`` falling through to the deprecated variable and a file with no
    ``[tools]`` taking the profile its runners agree on, while it is not empty. Raises :class:`SeedRefused` where the
    runners disagree while ``held`` has no ``tools`` entry, and where the variable is not a number."""
    tools = tuple(key for key in keys if key.startswith("tools."))
    if config.tool_profile_conflict is not None and not any(key in held for key in tools):
        raise SeedRefused(config.tool_profile_conflict)
    try:
        tick = resolve_tick_seconds(stored=held.get("tick_seconds"), stated=config.tick_seconds, environ=environ)
    except ValueError as exc:
        raise SeedRefused(f"{ENV_TICK_SECONDS} is not a number of seconds: {exc}") from exc
    table = deepcopy(dict(config.authored or {}))
    if tick.seed is not None:
        table["tick_seconds"] = tick.seed
    profile = (config.tool_path_prepend, config.tool_env_passthrough)
    if "tools" not in table and config.tool_profile_conflict is None and any(profile):
        table["tools"] = {"path_prepend": list(profile[0]), "env_passthrough": list(profile[1])}
    return HostSeedSource(table, tick.warning)


@dataclass(frozen=True)
class HostSettingsSeeder:
    """Seeds the host's record from its file, in one write, then its workspaces and subscriptions through
    ``seed_records``. A key the store holds an entry for, an unset included, is never touched."""

    config: HostConfig
    settings: IWriteHostSettings
    reader: HostSettingsReader
    seed_records: Callable[[], None]
    environ: Mapping[str, str]

    def seed(self) -> SeededHost:
        """Raises :class:`SeedRefused` as :func:`host_seed_source` does, and for a value that does not read or
        validate."""
        keys = tuple(self.reader.keys)
        source = host_seed_source(self.config, self.settings.snapshot().entries, keys, self.environ)
        try:
            self.settings.seed(ConfigView.unchecked(source.table), keys, validate=self.reader.validate)
            self.seed_records()
            _, effective = self.reader.snapshot()
        except (SettingsInvalid, ValueError) as exc:
            raise SeedRefused(str(exc)) from exc
        return SeededHost(effective, source.warning)


@collaborator
@dataclass(frozen=True)
class RunnerSettingsStoreFactory:
    """Builds the identity and settings stores bound to one runner, over the host's store."""

    build: Callable[[str], tuple[IRunnerIdentityStore, IWriteRunnerSettings]]

    def stores(self, runner_id: str) -> tuple[IRunnerIdentityStore, IWriteRunnerSettings]:
        return self.build(runner_id)


@dataclass(frozen=True)
class HostedRunnerSeeder:
    """Seeds each hosted runner over the host's settings and sealed tokens. ``tokens`` builds and readies the
    sealer; a refusal there raises :class:`SeedRefused` before any runner is seeded. ``environ`` is the host's
    environment, which each runner's token and projection read."""

    config: HostConfig
    host_settings: HostSettingsReader
    tokens: Callable[[], HubTokens]
    settings_stores: RunnerSettingsStoreFactory
    environ: Mapping[str, str]

    def seed(
        self,
        entries: Sequence[RunnerEntry],
        warn: Callable[[str], None],
        after_each: Callable[[], None] | None = None,
    ) -> list[BuiltRunner | HaltedRunner]:
        """Each runner's token imported, its settings seeded, and the runner projected over its stored token;
        ``warn`` receives each warning line, and ``after_each`` runs once each is seeded."""
        try:
            tokens = self.tokens()
        except ConfigError as exc:
            raise SeedRefused(str(exc)) from exc
        projections: list[BuiltRunner | HaltedRunner] = []
        for entry in entries:
            assert entry.id is not None
            stored = _import_token(self.config, entry, tokens, self.environ, warn)
            identity, settings = self.settings_stores.stores(entry.id)
            projections.append(
                _seed_runner(self.config, entry, stored, identity, settings, self.host_settings, self.environ)
            )
            if after_each is not None:
                after_each()
        return projections


def _print_warning(line: str) -> None:
    print(line, flush=True)


@dataclass(frozen=True)
class StoreHostedRunners:
    """The running host's source of a runner the store hosts, seeded as a start seeds it: the ``[[runner]]`` naming
    it, else its stored ``name``, its token imported and its settings seeded at the tick that starts it."""

    config: HostConfig
    seeder: HostedRunnerSeeder
    settings_stores: RunnerSettingsStoreFactory

    def built(self, runner_id: str) -> BuiltRunner | HaltedRunner:
        entry = next((entry for entry in self.config.runners if entry.id == runner_id), None)
        if entry is None:
            identity, settings = self.settings_stores.stores(runner_id)
            entry = self.config.hosted_entry(runner_id, stored_name(identity, settings, runner_id))
        try:
            (projection,) = self.seeder.seed([entry], _print_warning)
        except SeedRefused as exc:
            return HaltedRunner(entry.name, runner_id, (exc.message,))
        return projection


_hosted_runner_source_conforms: type[IHostedRunnerSource[BuiltRunner]] = StoreHostedRunners


def _import_token(
    config: HostConfig,
    entry: RunnerEntry,
    tokens: HubTokens,
    environ: Mapping[str, str],
    warn: Callable[[str], None],
) -> StoredToken:
    """One runner's deprecated-source token sealed unless it holds a row, warning when its row does not open or a
    deprecated source still holds a token the host no longer reads."""
    assert entry.id is not None
    resolved = config.token_for(entry, environ)
    outcome = import_hub_token(tokens, entry.id, resolved.value)
    stored = outcome.stored
    remedy = f"set it with {token_set_command(entry.name)}"
    if stored.state is StoredTokenState.UNREADABLE:
        warn(
            f"warning: runner {entry.name} ({entry.id}): {unreadable_token(stored.key_id)}, so it refuses until its "
            f"token is set again; {remedy}"
        )
    elif stored.state is StoredTokenState.OPENED and not outcome.imported and resolved.value:
        warn(
            f"warning: runner {entry.name} ({entry.id}): its hub token is sealed in the host store, so the token "
            f"{source_words(resolved, hub_token_variable(entry.name), entry.name)} still holds is no longer read; "
            f"to change it, {remedy}, then remove it there"
        )
    return stored


def _seed_runner(
    config: HostConfig,
    entry: RunnerEntry,
    stored: StoredToken,
    identity: IRunnerIdentityStore,
    settings: IWriteRunnerSettings,
    host_settings: HostSettingsReader,
    environ: Mapping[str, str],
) -> BuiltRunner | HaltedRunner:
    """One runner's settings seeded, then the runner projected over its stored token."""
    assert entry.id is not None
    reader = RunnerSettingsReader(config, entry, settings, host_settings=host_settings)
    try:
        if identity.runner_identity() is None:
            # An adopted runner first obtains its identity from registration. Use its authored configuration until
            # that happens; do not persist settings without the identity that owns them.
            resolved = reader.preview_seed()
        else:
            reader.seeder(settings).run()
            _, resolved = reader.snapshot()
    except (SettingsInvalid, ValueError) as exc:
        return HaltedRunner(entry.name, entry.id, (str(exc),))
    projection = config.project(replace(entry, own=resolved, errors=()), stored, environ)
    if isinstance(projection, HaltedRunner):
        return projection
    return replace(projection, config=replace(resolved, hub_token=stored.value), entry=entry)


def source_words(token: ResolvedToken, token_env: str, name: str) -> str:
    """Where ``token`` came from, in words."""
    if token.source is TokenSource.STORE:
        return f"the host store, set with {token_set_command(name)}"
    if token.source is TokenSource.HOST_FILE:
        return f"[hub_tokens] in {HOST_CONFIG_FILENAME}"
    if token.source is TokenSource.DOTENV:
        return f"{token_env} in .env"
    return f"${token_env}"
