"""``UrgencyStore.get_many`` — the wide urgency plural a page joins its chunks' urgencies to (component tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.scaffolding import hub_store_connections, migrated_hub_at, most_bound_per_statement
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.urgency.model import NO_MARK, Urgency, UrgencyId
from winter_fleet.hub.store.internal.urgency_store import UrgencyStore

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_get_many_answers_each_get_retired_included_drops_unknown_and_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    store = UrgencyStore(hub_store_connections(engine))
    ctx = ChangeContext(actor="test", door=Door.API)
    standard, change = Urgency.standard(ctx, at=_T0)
    ids = [UrgencyId(f"urg_{i}") for i in range(5)]
    for i, urgency_id in enumerate(ids):
        urgency = replace(standard, urgency_id=urgency_id, slug=f"u{i}")
        store.create(urgency, mark=NO_MARK, position=float(i + 10), change=replace(change, record_key=f"u{i}"))
    held = store.get(ids[1])
    assert held is not None
    retiring = held.set_retired(True, ctx, if_match=None, at=_T0)
    assert retiring is not None
    store.record_lifecycle(
        retiring[0], retired=True, from_revision=held.revision, at=_T0, by="test", change=retiring[1]
    )
    unknown = UrgencyId("urg_unknown")
    answers: list[dict[UrgencyId, Urgency]] = []

    assert most_bound_per_statement(engine, lambda: answers.append(store.get_many([*ids, unknown])), ids) == 2
    assert answers[0] == {urgency_id: store.get(urgency_id) for urgency_id in ids}
    assert answers[0][ids[1]].retired
    assert store.get_many([]) == {}
