"""Runner-owned host infrastructure registrations."""

from __future__ import annotations

import socket
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import tzinfo

from winter_fleet.foundation.clock import IClock, IMonotonicClock, local_zone
from winter_fleet.foundation.flags import FlagRegistry, Flags, resolve_flags, warn_held_keys, warn_ignored_flags
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.trace_export.settings import TracingSettings
from winter_fleet.runner.config import RunnerConfig, SubscriptionDeclaration
from winter_fleet.runner.config_keys import host_config_registry
from winter_fleet.runner.events.broker import EventBroker
from winter_fleet.runner.host_config import BuiltRunner, HostConfig
from winter_fleet.runner.host_file_runners import HostedEntries, HostFileRunners
from winter_fleet.runner.host_keys import host_token_keys
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_record_seed import HostRecordReads, HostRecordSeed
from winter_fleet.runner.host_records.service import SubscriptionRecordService, WorkspaceRecordService
from winter_fleet.runner.host_records_live import (
    HostRecordsReconcile,
    host_record_services,
    host_records_reconcile,
    host_report_source,
    host_workspaces,
    subscription_record_service,
    workspace_record_service,
)
from winter_fleet.runner.host_seeding import (
    HostedRunnerSeeder,
    HostSettingsSeeder,
    RunnerSettingsStoreFactory,
    StoreHostedRunners,
)
from winter_fleet.runner.host_settings_reader import HostSettingsInForce, HostSettingsReader
from winter_fleet.runner.hosted_runner_service import stopped_host_runner_service
from winter_fleet.runner.hosting.ports import (
    IHostedRunnerSource,
    IHostRunnerHub,
)
from winter_fleet.runner.hub.client import IHostRecordReader, IHostReportSource
from winter_fleet.runner.hub.host_options import HostHubOptions
from winter_fleet.runner.hub.sealed_tokens import HubTokens, IHostTokenKeys, IReadHubTokenRepository
from winter_fleet.runner.listeners import Listeners
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.loop.wake import WakeSignals
from winter_fleet.runner.marks.model import MarkFilesRoot
from winter_fleet.runner.process.child_env import ToolProfileHolder
from winter_fleet.runner.runner_ingest import (
    IngestOptions,
    OfflineStoreFiles,
    SeededHereRecords,
    host_ciphers,
    runner_ingest,
    source_hosts,
)
from winter_fleet.runner.settings.authoring import HostSettingsValidator
from winter_fleet.runner.settings.ports import (
    IReadHostPassSnapshot,
    IReadHostSettings,
    IWakeDrivers,
    IWriteHostSettings,
)
from winter_fleet.runner.store.runner_bound import RunnerSettingsAdapters
from winter_fleet.runner.tracing.host_options import HostTracingOptions, LentPlatformTracing, LentReceivedTelemetry
from winter_fleet.runner.transactions import IHostTransactions, IRunnerTransactions
from winter_fleet.runner.transfer.host_files import IHostStoreFiles
from winter_fleet.runner.transfer.ingest import ITokenFiles
from winter_fleet.runner.usage.external_usage_sample import IAttemptLaneRoster

#: What answers a resolution of the host record in force on a host that runs no host tick and serves no settings.
HOST_SETTINGS_IN_FORCE_ABSENT = "host settings in force"
#: What answers a resolution of the record services on an app built without a host root.
HOST_RECORDS_ABSENT = "host records"
#: What answers a resolution of the records reconcile on a host keeping no records.
HOST_RECORDS_RECONCILE_ABSENT = "host records reconcile"


@adapter_model
@dataclass(frozen=True)
class HostRuntimeOptions:
    """Borrowed runtime values not owned by an individual concept."""

    environ: Mapping[str, str]
    events: EventBroker | None = None
    tcp_socket: socket.socket | None = None
    #: Whether the host's token keys resolve at their first use rather than as the container opens.
    defer_token_keys: bool = False


def host_events(options: HostRuntimeOptions) -> EventBroker | None:
    return options.events


def host_zone(options: HostRuntimeOptions) -> tzinfo:
    return local_zone(options.environ)


def host_listeners(config: RunnerConfig, options: HostRuntimeOptions) -> Listeners:
    return Listeners.of(config, tcp=options.tcp_socket)


def host_tool_profile(config: RunnerConfig, options: HostRuntimeOptions) -> ToolProfileHolder:
    return ToolProfileHolder(config.tool_env(TracingSettings.of(options.environ)))


def host_flag_registry(config: RunnerConfig) -> FlagRegistry:
    return config.flag_registry


def host_flags(config: RunnerConfig) -> Flags:
    resolution = config.flag_resolution or resolve_flags(config.flag_registry, "runner", config.flags)
    log = get_logger("winter_fleet.runner")
    warn_ignored_flags(log, resolution)
    warn_held_keys(log, config.held_keys)
    return resolution.flags


def mark_files_root(config: RunnerConfig) -> MarkFilesRoot:
    return MarkFilesRoot(config.root)


def host_settings_reader(
    host: HostConfig, store: IReadHostSettings, pass_snapshot: IReadHostPassSnapshot
) -> HostSettingsReader:
    return HostSettingsReader(host, store, pass_snapshot)


def host_settings_in_force(
    reader: HostSettingsReader, tool_profile: ToolProfileHolder, options: HostRuntimeOptions, clock: IClock
) -> HostSettingsInForce:
    return HostSettingsInForce(
        reader, tool_profile=tool_profile, tracing=TracingSettings.of(options.environ), clock=clock
    )


def register_host_settings(registry: Registry) -> None:
    """Declare the host's settings reader, wake signals, record services and the root its mark images are
    under, which every host graph holds, once per host, and what the settings area's authoring takes from outside its
    package."""
    reader = registry.factory(host_settings_reader, lifetime=Lifetime.PROCESS)
    registry.alias(port(HostSettingsValidator), reader)
    wakes = registry.service(WakeSignals, lifetime=Lifetime.PROCESS)
    registry.alias(port(IWakeDrivers), wakes)
    registry.factory(host_config_registry, lifetime=Lifetime.PROCESS)
    registry.factory(mark_files_root, lifetime=Lifetime.PROCESS)
    registry.factory(workspace_record_service, lifetime=Lifetime.PROCESS)
    registry.factory(subscription_record_service, lifetime=Lifetime.PROCESS)
    registry.factory(host_record_services, lifetime=Lifetime.PROCESS)
    register_host_record_seed(registry)
    register_host_file_runners(registry)


def register_settings_in_force(registry: Registry) -> None:
    """Declare the host record in force, which the host tick snapshots, and the reconcile of its records."""
    in_force = registry.factory(host_settings_in_force, lifetime=Lifetime.PROCESS)
    registry.optional(port(HostSettingsInForce), in_force, lifetime=Lifetime.PROCESS)
    register_records_reconcile(registry)


def register_records_reconcile(registry: Registry) -> None:
    """Declare the reconcile of the host's workspaces and subscriptions against their records."""
    reconcile = registry.factory(host_records_reconcile, lifetime=Lifetime.PROCESS)
    registry.optional(port(HostRecordsReconcile), reconcile, lifetime=Lifetime.PROCESS)


def register_settings_in_force_absent(registry: Registry, *, records_reconcile: bool = False) -> None:
    """Declare the host record in force absent, for a host that runs no host tick, and the records reconcile absent
    unless ``records_reconcile`` declares it."""
    registry.absent(port(HostSettingsInForce), lifetime=Lifetime.PROCESS, label=HOST_SETTINGS_IN_FORCE_ABSENT)
    registry.optional(port(HostSettingsInForce), None, lifetime=Lifetime.PROCESS)
    if records_reconcile:
        register_records_reconcile(registry)
        return
    registry.absent(port(HostRecordsReconcile), lifetime=Lifetime.PROCESS, label=HOST_RECORDS_RECONCILE_ABSENT)
    registry.optional(port(HostRecordsReconcile), None, lifetime=Lifetime.PROCESS)


def register_host_settings_absent(registry: Registry) -> None:
    """Declare the host-free graph's host settings: the record services absent, the record in force ``None``."""
    registry.absent(port(WorkspaceRecordService), lifetime=Lifetime.PROCESS, label=HOST_RECORDS_ABSENT)
    registry.absent(port(SubscriptionRecordService), lifetime=Lifetime.PROCESS, label=HOST_RECORDS_ABSENT)
    registry.optional(port(HostSettingsInForce), None, lifetime=Lifetime.PROCESS)


def hosted_runner_settings_stores(adapters: RunnerSettingsAdapters) -> RunnerSettingsStoreFactory:
    return RunnerSettingsStoreFactory(adapters.stores)


def host_settings_seeder(
    config: HostConfig,
    settings: IWriteHostSettings,
    reader: HostSettingsReader,
    records: HostRecordSeed,
    transactions: IHostTransactions,
) -> HostSettingsSeeder:
    return HostSettingsSeeder(config, settings, reader, records.seed, transactions)


def hosted_runner_seeder(
    config: HostConfig,
    host_settings: HostSettingsReader,
    tokens: HubTokens,
    settings_stores: RunnerSettingsStoreFactory,
    transactions: IHostTransactions,
) -> HostedRunnerSeeder:
    return HostedRunnerSeeder(config, host_settings, tokens.ready_to_seal, settings_stores, transactions)


def register_hosted_runner_seeder(registry: Registry) -> None:
    """Declare the seeder of the host's settings record, and the seeder of a runner the store comes to host, over the
    host's settings reader and sealed tokens."""
    registry.factory(host_settings_seeder, lifetime=Lifetime.PROCESS)
    registry.factory(hosted_runner_settings_stores, lifetime=Lifetime.PROCESS)
    registry.factory(hosted_runner_seeder, lifetime=Lifetime.PROCESS)


def register_hosted_runners(registry: Registry) -> None:
    """Declare the seeder of a runner the store comes to host, and the running host's source of such a runner."""
    register_hosted_runner_seeder(registry)
    source = registry.service(StoreHostedRunners, lifetime=Lifetime.PROCESS)
    registry.alias(port(IHostedRunnerSource[BuiltRunner]), source)


def host_hub_token_keys(
    config: RunnerConfig, options: HostRuntimeOptions, sealed: IReadHubTokenRepository
) -> IHostTokenKeys:
    return host_token_keys(options.environ, HostLayout(config.root), sealed, deferred=options.defer_token_keys)


def register_host_token_keys(registry: Registry) -> None:
    """The keys the host's hub tokens are sealed and opened under."""
    registry.factory(host_hub_token_keys, lifetime=Lifetime.PROCESS)


def register_host_record_seed(registry: Registry) -> None:
    """The seed of the host file's tables into its records, and the reads of the records as they stand once seeded."""
    registry.service(HostRecordReads, lifetime=Lifetime.PROCESS)
    registry.service(HostRecordSeed, lifetime=Lifetime.PROCESS)


def register_host_file_runners(registry: Registry) -> None:
    """The hosting of the host file's runners, and the entries of the runners the store hosts."""
    registry.service(HostFileRunners, lifetime=Lifetime.PROCESS)
    registry.service(HostedEntries, lifetime=Lifetime.PROCESS)


def register_stopped_host_runner_service(registry: Registry) -> None:
    """The service adding and retiring a stopped host's runners, under the host's hub calls a verb borrows."""
    registry.context(port(IHostRunnerHub), lifetime=Lifetime.PROCESS)
    registry.factory(stopped_host_runner_service, lifetime=Lifetime.PROCESS)


def register_runner_ingest(registry: Registry, tokens: Ref[ITokenFiles]) -> None:
    """The ingest of one runner into a stopped host, over the host config, its hub calls and the ingest options a verb
    lends, the wall clock the store-file area provides, and the token files the root hands it, registering the
    store-file operations its file operations run over."""
    for key in (HostConfig, IHostRecordReader, IngestOptions):
        registry.context(port(key), lifetime=Lifetime.COMMAND)
    registry.factory(source_hosts, lifetime=Lifetime.COMMAND)
    registry.factory(host_ciphers, lifetime=Lifetime.COMMAND)
    registry.service(SeededHereRecords, lifetime=Lifetime.COMMAND)
    store_files = registry.service(OfflineStoreFiles, lifetime=Lifetime.COMMAND)
    registry.alias(port(IHostStoreFiles), store_files)
    registry.alias(port(ITokenFiles), tokens)
    registry.factory(runner_ingest, lifetime=Lifetime.COMMAND)


def register_host_infrastructure(registry: Registry) -> None:
    registry.factory(host_events, lifetime=Lifetime.PROCESS)
    registry.factory(host_zone, lifetime=Lifetime.PROCESS)
    registry.factory(host_listeners, lifetime=Lifetime.PROCESS)
    registry.factory(host_tool_profile, lifetime=Lifetime.PROCESS)
    registry.factory(host_flag_registry, lifetime=Lifetime.PROCESS)
    registry.factory(host_flags, lifetime=Lifetime.PROCESS)
    register_host_token_keys(registry)
    registry.factory(host_workspaces, lifetime=Lifetime.PROCESS)
    reports = registry.factory(host_report_source, lifetime=Lifetime.PROCESS)
    registry.alias(port(IHostReportSource), reports)


def register_runner_store_ports(registry: Registry, transactions: Ref[IRunnerTransactions]) -> None:
    """Alias each runner's unit-of-work opener onto the adapter the process root hands."""
    registry.alias(port(IRunnerTransactions), transactions)


def register_config_context(registry: Registry) -> None:
    """The borrowed config alone, for a root that opens a host's store and nothing else of the host."""
    registry.context(port(RunnerConfig), lifetime=Lifetime.PROCESS)


def register_store_host_contexts(registry: Registry) -> None:
    """The borrowed values a root over a host's store graph opens on: the config as the host and as its own view, the
    wall clock, and the runtime options."""
    register_config_context(registry)
    for key in (HostConfig, IClock, HostRuntimeOptions):
        registry.context(port(key), lifetime=Lifetime.PROCESS)


def register_infrastructure_contexts(registry: Registry) -> None:
    """The host scope's borrowed opening values."""
    register_store_host_contexts(registry)
    for key in (
        IMonotonicClock,
        HostHubOptions,
        HostTracingOptions,
        LentPlatformTracing,
        LentReceivedTelemetry,
        IAttemptLaneRoster,
    ):
        registry.context(port(key), lifetime=Lifetime.PROCESS)
    registry.context(port(HostTickInForce[SubscriptionDeclaration]), lifetime=Lifetime.PROCESS)
