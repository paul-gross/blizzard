"""A served host root over a migrated store, for the tests that open runner children on it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tests.support.host_files import host_config_of
from tests.support.runner_fakes import migrated_store_at
from winter_fleet.runner.composition import HostProcess, build_host_process
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_root import HostRoot


@contextmanager
def served_host_root(tmp_path: Path) -> Generator[tuple[HostProcess, HostRoot[Any, Any], RunnerConfig]]:
    """A host over a migrated store under ``tmp_path``, its production root, and the configuration a runner on it is
    built from; closes the root, then the host."""
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url, hub_url="http://127.0.0.1:9")
    config.data_dir.mkdir(parents=True, exist_ok=True)
    migrated_store_at(config.db_url)
    host_config = host_config_of(config)
    host = build_host_process(host_config)
    try:
        root = HostRoot[Any, Any].serving(host, host_config)
        try:
            yield host, root, config
        finally:
            root.close()
    finally:
        host.close()
