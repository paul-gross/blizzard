"""The host start's seed functions over a command root of their own, for a test that seeds a stopped host's store
without starting it: each opens :func:`host_command_root` over the store, calls the production function over the
root's collaborators, and closes the root before it returns."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import cast

from blizzard.foundation.clock import IClock
from blizzard.runner.cli import runtime
from blizzard.runner.cli.host_command_root import host_command_root
from blizzard.runner.host_config import BuiltRunner, HostConfig
from blizzard.runner.host_file_runners import HostedEntries, HostFileRunners
from blizzard.runner.host_record_seed import HostRecordReads, HostRecordSeed
from blizzard.runner.host_seeding import HostedRunnerSeeder
from blizzard.runner.host_settings_reader import HostSettingsReader
from blizzard.runner.hosting.model import HaltedRunner
from blizzard.runner.settings.ports import IWriteHostSettings


def seed_host(config: HostConfig, environ: Mapping[str, str], *, clock: IClock) -> HostConfig:
    """:func:`runtime.seed_host` over a root of its own; the host configuration its record and records resolve to."""
    with host_command_root(
        config,
        clock=clock,
        environ=environ,
        collaborators={"settings": IWriteHostSettings, "reader": HostSettingsReader, "seed": HostRecordSeed},
    ) as opened:
        return runtime.seed_host(
            config,
            environ,
            settings=cast(IWriteHostSettings, opened["settings"]),
            reader=cast(HostSettingsReader, opened["reader"]),
            seed=cast(HostRecordSeed, opened["seed"]),
        )


def seed_runners(
    config: HostConfig, *, clock: IClock, records_seeded: bool = False
) -> tuple[list[BuiltRunner], list[HaltedRunner]]:
    """:func:`runtime.seed_runners` over a root of its own, the host's records seeded first unless
    ``records_seeded``."""
    with host_command_root(
        config,
        clock=clock,
        environ=os.environ,
        collaborators={
            "seed": HostRecordSeed,
            "reads": HostRecordReads,
            "file_runners": HostFileRunners,
            "entries": HostedEntries,
            "seeder": HostedRunnerSeeder,
        },
    ) as opened:
        return runtime.seed_runners(
            seed=cast(HostRecordSeed, opened["seed"]),
            reads=cast(HostRecordReads, opened["reads"]),
            file_runners=cast(HostFileRunners, opened["file_runners"]),
            entries=cast(HostedEntries, opened["entries"]),
            seeder=cast(HostedRunnerSeeder, opened["seeder"]),
            records_seeded=records_seeded,
        )
