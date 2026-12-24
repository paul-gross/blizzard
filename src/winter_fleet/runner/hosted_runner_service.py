"""The service that adds and retires a host's runners, built over the host's stores, its admitted runners' repositories
and sealed tokens, the judge of a new runner's settings and the host's hub calls — for a running host and a stopped one
alike."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_config import HostConfig
from winter_fleet.runner.host_settings_reader import HostSettingsReader
from winter_fleet.runner.hosting.ports import (
    HostKeyUnusable,
    IAdmittedRunners,
    IHostRunnerHub,
    IReadRunnerNames,
    IRunnerTokenSealer,
    IWriteAdmittedHubToken,
    IWriteHostedRunnerRepository,
)
from winter_fleet.runner.hosting.roster import recorded_name
from winter_fleet.runner.hosting.service import HostedRunnerService
from winter_fleet.runner.hub.sealed_tokens import HubTokens
from winter_fleet.runner.marks.images import MarkImages
from winter_fleet.runner.settings_reader import RunnerEntriesJudge
from winter_fleet.runner.transactions import IHostTransactions


@dataclass(frozen=True)
class _HostedRunnerNames:
    """A hosted runner's ``[[runner]]`` name, else its stored one, read for every runner at once."""

    host: HostConfig
    names: IReadRunnerNames

    def names_of(self, runner_ids: Sequence[str]) -> Mapping[str, str]:
        declared = {entry.id: entry.name for entry in self.host.runners if entry.id is not None}
        recorded = self.names.recorded_names() if any(runner_id not in declared for runner_id in runner_ids) else {}
        return {runner_id: declared.get(runner_id) or recorded_name(recorded, runner_id) for runner_id in runner_ids}

    def declared_names(self) -> frozenset[str]:
        return frozenset(entry.name for entry in self.host.runners)


@dataclass(frozen=True)
class _NewRunnerSettings:
    """A new runner's entries judged as a store-only runner's are, over the host as ``host`` reads it at the add —
    its workspaces and subscriptions as their records state them — before its hub mints its id."""

    host: Callable[[], HostConfig]
    images: MarkImages

    def problems(self, name: str, entries: Mapping[str, Entry]) -> Mapping[str, str]:
        host = self.host()
        try:
            runner = host.hosted_entry(None, name)
        except (ConfigError, ValueError) as exc:
            return {"name": str(exc)}
        sets = {key: entry.value for key, entry in entries.items() if not entry.at_default}
        return {**self.images.problems(sets), **RunnerEntriesJudge(host, runner).validate(entries)}


@collaborator
@dataclass(frozen=True)
class _SealingTokens:
    """The host's sealed tokens, their key resolved at each add, minting its first generation when it holds none."""

    tokens: Callable[[], HubTokens]

    def ready(self) -> IRunnerTokenSealer:
        try:
            return self.tokens().proven_to_seal()
        except (ConfigError, OSError) as exc:
            raise HostKeyUnusable(str(exc)) from exc


def hosted_runner_service(
    host: HostConfig,
    *,
    hosted: IWriteHostedRunnerRepository,
    names: IReadRunnerNames,
    admitted: IAdmittedRunners,
    hub_tokens: IWriteAdmittedHubToken,
    transactions: IHostTransactions,
    tokens: Callable[[], HubTokens],
    judged: Callable[[], HostConfig],
    images: MarkImages,
    hub: IHostRunnerHub,
    clock: IClock,
) -> HostedRunnerService:
    """The service adding and retiring ``host``'s runners under the host's token through ``hub``: each new runner
    judged against the host ``judged`` reads at the add, admitted through ``admitted`` in a unit ``transactions``
    opens, its token sealed by ``tokens``, whose key each add readies before the hub is asked."""
    return HostedRunnerService(
        hosted=hosted,
        admitted=admitted,
        stored_names=names,
        hub_tokens=hub_tokens,
        transactions=transactions,
        settings=_NewRunnerSettings(judged, images),
        names=_HostedRunnerNames(host, names),
        tokens=_SealingTokens(tokens),
        hub=hub,
        clock=clock,
    )


def stopped_host_runner_service(
    host: HostConfig,
    hosted: IWriteHostedRunnerRepository,
    names: IReadRunnerNames,
    admitted: IAdmittedRunners,
    hub_tokens: IWriteAdmittedHubToken,
    transactions: IHostTransactions,
    tokens: HubTokens,
    reader: HostSettingsReader,
    images: MarkImages,
    hub: IHostRunnerHub,
    clock: IClock,
) -> HostedRunnerService:
    """A stopped host's service, judging a new runner by the host its settings reader resolves from the records."""
    return hosted_runner_service(
        host,
        hosted=hosted,
        names=names,
        admitted=admitted,
        hub_tokens=hub_tokens,
        transactions=transactions,
        tokens=tokens.ready_to_seal,
        judged=reader.current,
        images=images,
        hub=hub,
        clock=clock,
    )
