"""What the offline invariant roots acquire and release, and the seeded hub breach their tests share."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from tests.support.scaffolding import stamp
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub import composition as hub_composition
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.store import schema as hub_schema
from winter_fleet.runner.store.internal import host_infrastructure


@dataclass
class Engines:
    """Each engine opened and disposed, by the owning store's name, in order."""

    events: list[str] = field(default_factory=list[str])


def watch_engines(monkeypatch: pytest.MonkeyPatch) -> Engines:
    """Record every engine either offline root opens and disposes."""
    seen = Engines()

    def watched(store: str, create: Callable[[str], sa.Engine]) -> Callable[[str], sa.Engine]:
        def opened(url: str) -> sa.Engine:
            engine = create(url)
            seen.events.append(f"open {store}")
            dispose = engine.dispose

            def disposed(*args: Any, **kwargs: Any) -> None:
                seen.events.append(f"dispose {store}")
                dispose(*args, **kwargs)

            monkeypatch.setattr(engine, "dispose", disposed)
            return engine

        return opened

    monkeypatch.setattr(host_infrastructure, "create_engine_from_url", watched("runner", create_engine_from_url))
    monkeypatch.setattr(hub_composition, "open_hub_engine", watched("hub", hub_composition.open_hub_engine))
    return seen


def land_twice(config: HubConfig) -> None:
    """Seed one repository landed twice for one chunk, which breaks ``hub:per-repo-land-idempotent``."""
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            for _ in range(2):
                conn.execute(
                    sa.insert(hub_schema.delivery_repo_landed).values(
                        stamp(
                            hub_schema.delivery_repo_landed,
                            chunk_id="ch_1",
                            repo="toy-api",
                            commit_hash="abc",
                            landed_at=datetime(2026, 7, 14, tzinfo=UTC),
                        )
                    )
                )
    finally:
        engine.dispose()
