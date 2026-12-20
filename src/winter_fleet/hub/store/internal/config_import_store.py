"""SQLAlchemy adapter for the legacy-config carry-over (package-private).

The caller's unit, which declared the import's keyed locks, runs the whole import through the per-record create bodies —
so each keeps its in-transaction checks —, links what it created through the link bodies, and appends the
``config_import`` fact last. The fact is re-checked first inside the same unit, so two racing imports write once."""

from __future__ import annotations

import json

from sqlalchemy import func, insert, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.hub.domain.config.carry_over import (
    CommitCoordinate,
    ConfigImportFact,
    IConfigImportWriter,
    IReadConfigImports,
    LegacyImport,
    LegacyImportRefused,
)
from winter_fleet.hub.domain.config.changes import ConfigChange
from winter_fleet.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialAuthorityTaken,
    CredentialSlugTaken,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import ForgeOriginTaken, ForgeSlugTaken
from winter_fleet.hub.domain.config.records import ConfiguredLink
from winter_fleet.hub.domain.config.repositories import RepositoryCoordinateTaken, RepositorySlugTaken
from winter_fleet.hub.domain.config.work_sources import WorkSourceLocatorTaken, WorkSourceSlugTaken
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import credential_record_store as credential_writes

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import forge_record_store as forge_writes

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import project_link_store as link_writes

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import repository_record_store as repository_writes

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal import work_source_record_store as work_source_writes

# A declared exception of bzh:sibling-adapter-independence: config import writes every imported fact in one transaction.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.secret_store import insert_secret
from winter_fleet.hub.store.schema import artifacts, config_import_facts
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for

#: What a create body's in-transaction checks raise when a concurrent write took its claim first.
_REFUSALS = (
    ConfigFieldError,
    ForgeSlugTaken,
    ForgeOriginTaken,
    WorkSourceSlugTaken,
    WorkSourceLocatorTaken,
    RepositorySlugTaken,
    RepositoryCoordinateTaken,
)


def _recorded(conn: Connection) -> bool:
    return conn.execute(select(config_import_facts.c.id).limit(1)).first() is not None


def _append_fact(conn: Connection, fact: ConfigImportFact) -> None:
    read = {
        "config_path": fact.read.config_path,
        "sources": list(fact.read.sources),
        "variables": list(fact.read.variables),
    }
    conn.execute(
        insert(config_import_facts).values(imported_at=fact.imported_at, actor=fact.actor, read=json.dumps(read))
    )


class ConfigImportStore:
    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def recorded(self) -> bool:
        with self._store.read("recorded") as conn:
            return _recorded(conn)

    def commit_coordinates(self) -> list[CommitCoordinate]:
        repo = func.coalesce(artifacts.c.repo, artifacts.c.name)
        with self._store.read("commit_coordinates") as conn:
            rows = conn.execute(
                self._store.select(artifacts, artifacts.c.forge, repo.label("repo"))
                .where(artifacts.c.kind == ArtifactKind.GIT_COMMIT.value)
                .distinct()
                .order_by(artifacts.c.forge, repo)
            ).all()
        return [CommitCoordinate(forge=row.forge, repo=row.repo) for row in rows]

    def write(self, imported: LegacyImport, *, transaction: LockedTransaction) -> bool:
        conn = connection_for(self._store, transaction)
        relied_on = [
            *(key for source, _ in imported.work_sources for key in source.locks()),
            *(key for repository, _ in imported.repositories for key in repository.locks()),
            *(lock for link, _ in imported.links if (lock := link.lock()) is not None),
        ]
        for key in relied_on:
            connection_for(self._store, transaction, key=key)
        if _recorded(conn):
            return False
        for secret in imported.secrets:
            try:
                insert_secret(
                    conn,
                    secret.name,
                    sealed=secret.sealed,
                    at=secret.change.recorded_at,
                    by=secret.change.actor,
                    change=secret.change,
                )
            except IntegrityError as exc:  # a concurrent create won the race
                raise LegacyImportRefused(f"secret {secret.name} was created while importing") from exc
        try:
            for forge, change in imported.forges:
                forge_writes.insert_forge(conn, forge, change)
            for credential, change in imported.credentials:
                _raise_verdict(imported, credential.credential_id)
                _insert_credential(conn, credential, change)
            for source, change in imported.work_sources:
                _raise_verdict(imported, source.work_source_id)
                work_source_writes.insert_record(conn, source, change)
            for repository, change in imported.repositories:
                _raise_verdict(imported, repository.repository_id)
                repository_writes.insert_record(conn, repository, change)
        except _REFUSALS as exc:
            raise LegacyImportRefused(str(exc)) from exc
        for link, change in imported.links:
            _insert_link(conn, link, change)
        _append_fact(conn, imported.fact)
        return True


def _insert_credential(conn: Connection, credential: ConfiguredCredential, change: ConfigChange) -> None:
    """Insert ``credential``; :class:`LegacyImportRefused` when a concurrent write took its slug or authority first."""
    try:
        with conn.begin_nested():
            credential_writes.insert_credential(conn, credential, change)
    except (IntegrityError, CredentialSlugTaken, CredentialAuthorityTaken) as exc:
        raise LegacyImportRefused(f"credential {credential.slug} was created while importing") from exc


def _raise_verdict(imported: LegacyImport, record_id: str) -> None:
    """Raise the refusal the domain judged the record ``record_id`` earns, where its write would run."""
    if (verdict := imported.verdicts.get(record_id)) is not None:
        raise verdict


def _insert_link(conn: Connection, link: ConfiguredLink, change: ConfigChange) -> None:
    link_writes.insert_link(conn, link_writes.LINK_KINDS[link.KIND], link.project_id, link.target(), change)


_config_import_reader_conforms: type[IReadConfigImports] = ConfigImportStore


_config_import_writer_conforms: type[IConfigImportWriter] = ConfigImportStore
