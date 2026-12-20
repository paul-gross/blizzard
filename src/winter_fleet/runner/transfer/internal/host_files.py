"""The host-disk adapter of :class:`~winter_fleet.runner.transfer.host_files.IHostFiles`."""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from winter_fleet.runner.transfer.host_files import IHostFiles, IHostStoreFiles

__all__ = ["HostFiles", "backup_sqlite"]

#: The name prefix of an ingest's store-copy directory.
_COPY_PREFIX = "ingest-copy-"


def backup_sqlite(database: Path, copy: Path) -> None:
    """Copy the SQLite store ``database`` into ``copy`` through SQLite's backup API, read over a read-only connection:
    the copy holds every committed transaction, its write-ahead log's among them, and neither the database nor its log
    is written — a read-only connection runs no checkpoint."""
    with (
        contextlib.closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as source,
        contextlib.closing(sqlite3.connect(copy)) as destination,
    ):
        source.backup(destination)


@dataclass(frozen=True)
class HostFiles:
    """An ingest's file operations on the host's disk. The store-file lookup, store URL, set-aside and host hold it
    shares with the offline store verbs are ``store``'s, lent by the edge."""

    store: IHostStoreFiles

    def store_file(self, db_url: str) -> Path:
        return self.store.store_file(db_url)

    def store_url(self, database: Path) -> str:
        return self.store.store_url(database)

    def resolved(self, path: Path) -> Path:
        return path.resolve()

    def exists(self, path: Path) -> bool:
        return path.exists()

    @contextlib.contextmanager
    def copy_of(self, store: Path, beside: Path) -> Generator[Path, None, None]:
        # The caller holds the host's lock, so a copy left here is one a killed run never removed.
        for stale in beside.glob(f"{_COPY_PREFIX}*"):
            shutil.rmtree(stale, ignore_errors=True)
        directory = Path(tempfile.mkdtemp(prefix=_COPY_PREFIX, dir=beside))
        try:
            copy = directory / store.name
            backup_sqlite(store, copy)
            yield copy
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def copy_path(self, src: Path, dst: Path) -> None:
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        elif src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    def make_directory(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)

    def set_aside(self, store: Path, *, now: datetime) -> tuple[Path, ...]:
        return self.store.set_aside(store, now=now)

    def hold(
        self, root: Path, probe: Callable[[Path], str | None], refusal: Callable[[str], Exception]
    ) -> AbstractContextManager[None]:
        return self.store.hold(root, probe, refusal)


_host_files_conforms: type[IHostFiles] = HostFiles
