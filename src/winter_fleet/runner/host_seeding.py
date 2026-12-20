"""The hosting area's edge: seeding the host's settings record from its file; seeding a hosted runner — its settings
seeded, and the runner projected over its stored token — and the running host's source of a runner the store hosts."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.settings_record.refusals import SettingsInvalid
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import BuiltRunner, HostConfig, RunnerEntry
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hosting.names import stored_name
from winter_fleet.runner.hosting.ports import IHostedRunnerSource
from winter_fleet.runner.hub.identity import IRunnerIdentityStore
from winter_fleet.runner.hub.sealed_tokens import (
    HubTokens,
    StoredToken,
    StoredTokenState,
    token_set_command,
    unreadable_token,
)
from winter_fleet.runner.settings.ports import IWriteHostSettings, IWriteRunnerSettings
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.transactions import IRunnerTransactions, host_settings_lock


class SeedRefused(Exception):
    """A seed the host refuses: its settings record cannot be seeded, or its token sealer cannot be built or
    readied, so no runner is seeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def host_seed_source(config: HostConfig, held: Mapping[str, Entry], keys: Sequence[str]) -> Mapping[str, Any]:
    """The table the host's record is seeded from: the host file's, a file with no ``[tools]`` taking the profile its
    runners agree on, while it is not empty. Raises :class:`SeedRefused` where the runners disagree while ``held`` has
    no ``tools`` entry."""
    tools = tuple(key for key in keys if key.startswith("tools."))
    if config.tool_profile_conflict is not None and not any(key in held for key in tools):
        raise SeedRefused(config.tool_profile_conflict)
    table = deepcopy(dict(config.authored or {}))
    profile = (config.tool_path_prepend, config.tool_env_passthrough)
    if "tools" not in table and config.tool_profile_conflict is None and any(profile):
        table["tools"] = {"path_prepend": list(profile[0]), "env_passthrough": list(profile[1])}
    return table


@dataclass(frozen=True)
class HostSettingsSeeder:
    """Seeds the host's record from its file, in one write, then its workspaces and subscriptions through
    ``seed_records``. A key the store holds an entry for, an unset included, is never touched."""

    config: HostConfig
    settings: IWriteHostSettings
    reader: HostSettingsReader
    seed_records: Callable[[], None]
    transactions: IRunnerTransactions

    def seed(self) -> HostConfig:
        """The host configuration the seeded record and records resolve to. Raises :class:`SeedRefused` as
        :func:`host_seed_source` does, and for a value that does not read or validate."""
        keys = tuple(self.reader.keys)
        source = host_seed_source(self.config, self.settings.snapshot().entries, keys)
        try:
            with self.transactions.begin() as unit:
                self.settings.seed(
                    ConfigView.unchecked(source),
                    keys,
                    validate=self.reader.validate,
                    transaction=unit.lock_set(keys=[host_settings_lock()]),
                )
            self.seed_records()
            _, effective = self.reader.snapshot()
        except (SettingsInvalid, ValueError) as exc:
            raise SeedRefused(str(exc)) from exc
        return effective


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
    sealer; a refusal there raises :class:`SeedRefused` before any runner is seeded."""

    config: HostConfig
    host_settings: HostSettingsReader
    tokens: Callable[[], HubTokens]
    settings_stores: RunnerSettingsStoreFactory
    transactions: IRunnerTransactions

    def seed(
        self,
        entries: Sequence[RunnerEntry],
        warn: Callable[[str], None],
    ) -> list[BuiltRunner | HaltedRunner]:
        """Each runner's settings seeded, and the runner projected over its stored token; ``warn`` receives each
        warning line."""
        try:
            tokens = self.tokens()
        except ConfigError as exc:
            raise SeedRefused(str(exc)) from exc
        projections: list[BuiltRunner | HaltedRunner] = []
        for entry in entries:
            assert entry.id is not None
            stored = _stored_token(entry, tokens, warn)
            identity, settings = self.settings_stores.stores(entry.id)
            projections.append(
                _seed_runner(self.config, entry, stored, identity, settings, self.host_settings, self.transactions)
            )
        return projections


def _print_warning(line: str) -> None:
    print(line, flush=True)


@dataclass(frozen=True)
class StoreHostedRunners:
    """The running host's source of a runner the store hosts, seeded as a start seeds it: the ``[[runner]]`` naming
    it, else its stored ``name``, its settings seeded at the tick that starts it."""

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


def _stored_token(entry: RunnerEntry, tokens: HubTokens, warn: Callable[[str], None]) -> StoredToken:
    """One runner's stored token, warning when its row does not open."""
    assert entry.id is not None
    stored = tokens.stored(entry.id)
    if stored.state is StoredTokenState.UNREADABLE:
        warn(
            f"warning: runner {entry.name} ({entry.id}): {unreadable_token(stored.key_id)}, so it refuses until its "
            f"token is set again; set it with {token_set_command(entry.name)}"
        )
    return stored


def _seed_runner(
    config: HostConfig,
    entry: RunnerEntry,
    stored: StoredToken,
    identity: IRunnerIdentityStore,
    settings: IWriteRunnerSettings,
    host_settings: HostSettingsReader,
    transactions: IRunnerTransactions,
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
            reader.seeder(settings, transactions).run()
            _, resolved = reader.snapshot()
    except (SettingsInvalid, ValueError) as exc:
        return HaltedRunner(entry.name, entry.id, (str(exc),))
    projection = config.project(replace(entry, own=resolved, errors=()), stored)
    if isinstance(projection, HaltedRunner):
        return projection
    return replace(projection, config=replace(resolved, hub_token=stored.value), entry=entry)
