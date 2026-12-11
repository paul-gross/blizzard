"""The transfer area's aliases onto the host store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Ref, Registry, port
from blizzard.runner.transfer.host_files import IHostFiles, IHostStoreFiles
from blizzard.runner.transfer.ingest import IIngestStores
from blizzard.runner.transfer.internal.host_files import HostFiles
from blizzard.runner.transfer.rows import IReadHostIngestRepository, IWriteHostIngestRepository
from blizzard.runner.transfer.runner_stores import IRunnerBoundStoresFactory


def register_host_files(registry: Registry) -> None:
    """Declare an ingest's file operations on the host's disk, over the store-file operations the verb lends."""
    registry.context(port(IHostStoreFiles), lifetime=Lifetime.COMMAND)
    files = registry.service(HostFiles, lifetime=Lifetime.COMMAND)
    registry.alias(port(IHostFiles), files)


def register_host_store_ports(
    registry: Registry,
    host_ingests: Ref[IWriteHostIngestRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadHostIngestRepository), host_ingests)
    registry.alias(port(IWriteHostIngestRepository), host_ingests)


def register_store_file_ports(registry: Registry, files: Ref[IIngestStores]) -> None:
    """Alias the ingest's stores, and the factory a runner reset moves one runner's rows through, onto the store-file
    reach the root hands this area."""
    registry.alias(port(IIngestStores), files)
    registry.alias(port(IRunnerBoundStoresFactory), files)
