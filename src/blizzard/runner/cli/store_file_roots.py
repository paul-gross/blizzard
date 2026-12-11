"""The roots of the runner verbs that move whole store files while the host is down: ``store reset`` and ``ingest``.

Each opens one ``COMMAND``-lifetime scope over only the areas its verb selects, holding no engine on the host's store:
the reach into store files by URL, with the host-directory administration for a reset and the ingest's own
collaborators for an ingest. It composes areas and registers nothing itself."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

from blizzard.cli import command_root
from blizzard.foundation.clock import IClock
from blizzard.foundation.registry.interface import Registry, port
from blizzard.foundation.registry.scopes import ScopeValues, supply
from blizzard.runner import wiring as runner_wiring
from blizzard.runner.cli import runtime_wiring
from blizzard.runner.cli.host_directories import HostDirectories, HostDirectoryCarrier
from blizzard.runner.host_config import HostConfig
from blizzard.runner.hub import wiring as hub
from blizzard.runner.hub.client import IHostRecordReader
from blizzard.runner.runner_ingest import IngestOptions, OfflineStoreFiles
from blizzard.runner.store import wiring as store
from blizzard.runner.transfer import wiring as transfer
from blizzard.runner.transfer.host_files import IHostStoreFiles
from blizzard.runner.transfer.ingest import RunnerIngest
from blizzard.runner.transfer.runner_stores import IRunnerBoundStoresFactory


def _store_files_area(registry: Registry) -> None:
    transfer.register_store_file_ports(registry, store.register_runner_store_files(registry))


def _ingest_area(registry: Registry) -> None:
    runner_wiring.register_runner_ingest(registry, hub.register_token_files(registry))


#: The areas a reset's root composes: the host-directory administration, and the reach into whole store files.
RESET_AREAS: tuple[command_root.Area, ...] = (runtime_wiring.register, _store_files_area)

#: The areas an ingest's root composes: the reach into whole store files, the ingest's file operations, and the
#: ingest's own collaborators.
INGEST_AREAS: tuple[command_root.Area, ...] = (_store_files_area, transfer.register_host_files, _ingest_area)


@contextmanager
def reset_root(
    carrier: HostDirectoryCarrier, *, clock: IClock, owner: str
) -> Generator[tuple[HostDirectories, IRunnerBoundStoresFactory]]:
    """The host-directory administration over ``carrier``, and the factory a runner reset moves one runner's rows
    through, resolved from one root over :data:`RESET_AREAS`; the root closes when the block ends."""
    with command_root.command_scope(
        RESET_AREAS,
        owner=owner,
        values=ScopeValues((supply(runtime_wiring.CARRIER, carrier), supply(port(IClock), clock))),
        collaborators={"directories": HostDirectories, "rows": cast(type[object], IRunnerBoundStoresFactory)},
    ) as resolved:
        yield cast(HostDirectories, resolved["directories"]), cast(IRunnerBoundStoresFactory, resolved["rows"])


@contextmanager
def ingest_root(
    host: HostConfig, hub_client: IHostRecordReader, options: IngestOptions, *, clock: IClock, owner: str
) -> Generator[RunnerIngest]:
    """The ingest into ``host``, reaching its hub through ``hub_client``, resolved from one root over
    :data:`INGEST_AREAS`; the root closes when the block ends."""
    with command_root.command_scope(
        INGEST_AREAS,
        owner=owner,
        values=ScopeValues(
            (
                supply(port(HostConfig), host),
                supply(port(IHostRecordReader), hub_client),
                supply(port(IngestOptions), options),
                supply(port(IHostStoreFiles), OfflineStoreFiles()),
                supply(port(IClock), clock),
            )
        ),
        collaborators={"ingest": RunnerIngest},
    ) as resolved:
        yield cast(RunnerIngest, resolved["ingest"])
