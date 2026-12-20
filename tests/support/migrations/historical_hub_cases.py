"""Peer schemas and related seed rows for historical hub migration cases."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from tests.support.migrations.project_columns_migration import insert
from tests.support.migrations.store_backends import Backend, Selection, postgres_database
from tests.support.scaffolding import default_project, default_tenant, seed_graph
from winter_fleet.foundation.store.engine import create_engine_from_url


@contextmanager
def peer_engine(backend: Backend, selection: Selection, root: Path) -> Generator[sa.Engine]:
    if backend is Backend.SQLITE:
        engine = create_engine_from_url(f"sqlite:///{root / 'peer.db'}")
        try:
            yield engine
        finally:
            engine.dispose()
    else:
        assert selection.postgres_url is not None
        with postgres_database(selection.postgres_url, prefix="fixture_peer") as url:
            engine = create_engine_from_url(url)
            try:
                yield engine
            finally:
                engine.dispose()


def seed_repository(engine: sa.Engine) -> tuple[str, str]:
    tenant = str(default_tenant(engine))
    project = str(default_project(engine))
    insert(engine, "forges", [{"forge_id": "forge", "tenant_id": tenant}])
    insert(engine, "secrets", [{"tenant_id": tenant, "name": "secret"}])
    insert(
        engine,
        "repositories",
        [{"repository_id": "repo", "tenant_id": tenant, "forge_id": "forge", "secret_name": "secret"}],
    )
    return tenant, project


def seed_chunk(engine: sa.Engine, tenant: str, project: str) -> None:
    at = datetime(2026, 11, 11, tzinfo=UTC)
    with engine.begin() as conn:
        seed_graph(conn, "graph", at=at)
    insert(
        engine,
        "chunks",
        [{"chunk_id": "chunk", "graph_id": "graph", "tenant_id": tenant, "project_id": project, "minted_at": at}],
    )
