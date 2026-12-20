"""``RoutineBaselineService``: the per-scope delta
baseline a routine has swept, composed over doubled seams."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from winter_fleet.foundation.ids import Id
from winter_fleet.hub.domain.chunk.ports.delivery import IReadChunkDeliveryRepository
from winter_fleet.hub.domain.garden.findings.model import FindingSet, IReadFindingSetRepository
from winter_fleet.hub.domain.garden.routines import Routine
from winter_fleet.hub.domain.garden.runs.baselines import (
    MalformedFindingSetIdError,
    RepoLandings,
    RoutineBaselineService,
)

_PROJECT = "proj_test"
_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_ROUTINE = Routine(
    routine_id="rtn_1",
    slug="gardening",
    name="gardening",
    graph_name="default",
    default_scope_slug="blizzard",
    created_at=_T0,
    project_id=_PROJECT,
)


def _finding_set_id(at: datetime) -> str:
    return Id.mint_at("fins", at).value


@dataclass
class _FakeFindingSets:
    by_routine: dict[str, list[FindingSet]] = field(default_factory=dict[str, list[FindingSet]])

    def newest_by_scope_for_routine(self, project_id: str, routine_name: str) -> list[FindingSet]:
        return [fs for fs in self.by_routine.get(routine_name, []) if fs.project_id == project_id]

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


@dataclass
class _FakeDelivery:
    counts: dict[tuple[str, datetime], int] = field(default_factory=dict[tuple[str, datetime], int])
    reads: list[set[tuple[str, datetime]]] = field(default_factory=list[set[tuple[str, datetime]]])

    def count_landed_since_for(self, pairs: Iterable[tuple[str, datetime]]) -> dict[tuple[str, datetime], int]:
        self.reads.append(set(pairs))
        return {pair: self.counts.get(pair, 0) for pair in self.reads[-1]}

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(f"should not touch {name!r}")


def _service(
    *, finding_sets: _FakeFindingSets | None = None, delivery: _FakeDelivery | None = None
) -> tuple[RoutineBaselineService, _FakeFindingSets, _FakeDelivery]:
    finding_sets = finding_sets or _FakeFindingSets()
    delivery = delivery or _FakeDelivery()
    service = RoutineBaselineService(
        finding_sets=cast(IReadFindingSetRepository, finding_sets),
        delivery=cast(IReadChunkDeliveryRepository, delivery),
    )
    return service, finding_sets, delivery


def test_a_swept_pair_yields_its_baseline_with_the_instant_decoded_from_the_id() -> None:
    finding_set_id = _finding_set_id(_T0)
    finding_set = FindingSet(
        project_id=_PROJECT,
        finding_set_id=finding_set_id,
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={"blizzard": "a1b2c3d"},
        measurement=None,
    )
    delivery = _FakeDelivery(counts={("blizzard", _T0): 7})
    service, *_ = _service(finding_sets=_FakeFindingSets(by_routine={"gardening": [finding_set]}), delivery=delivery)

    baselines = service.baselines_for(_ROUTINE)

    assert len(baselines) == 1
    baseline = baselines[0]
    assert baseline.scope_slug == "blizzard"
    assert baseline.finding_set_id == finding_set_id
    assert baseline.recorded_at == _T0
    assert baseline.repos == [RepoLandings(repo="blizzard", revision="a1b2c3d", landed_since=7)]


def test_an_unswept_pair_yields_no_entry_at_all() -> None:
    service, *_ = _service()

    assert service.baselines_for(_ROUTINE) == []


def test_landed_since_is_read_once_for_every_repo_against_its_sets_recorded_instant() -> None:
    older_at, newer_at = _T0, datetime(2026, 2, 1, tzinfo=UTC)
    sets = [
        FindingSet(
            project_id=_PROJECT,
            finding_set_id=_finding_set_id(at),
            artifact_id=f"art_{scope}",
            chunk_id="ch_1",
            scope_slug=scope,
            routine_name="gardening",
            revisions={"blizzard": "a1", "web": "b2"},
            measurement=None,
        )
        for scope, at in (("one", older_at), ("two", newer_at))
    ]
    delivery = _FakeDelivery(counts={("blizzard", older_at): 3, ("blizzard", newer_at): 1})
    service, *_ = _service(finding_sets=_FakeFindingSets(by_routine={"gardening": sets}), delivery=delivery)

    baselines = {b.scope_slug: b for b in service.baselines_for(_ROUTINE)}

    assert delivery.reads == [{("blizzard", older_at), ("web", older_at), ("blizzard", newer_at), ("web", newer_at)}]
    assert [r.landed_since for r in baselines["one"].repos] == [3, 0]
    assert [r.landed_since for r in baselines["two"].repos] == [1, 0]


def test_baselines_are_ordered_newest_swept_first() -> None:
    older = FindingSet(
        project_id=_PROJECT,
        finding_set_id=_finding_set_id(datetime(2026, 1, 1, tzinfo=UTC)),
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )
    newer = FindingSet(
        project_id=_PROJECT,
        finding_set_id=_finding_set_id(datetime(2026, 2, 1, tzinfo=UTC)),
        artifact_id="art_2",
        chunk_id="ch_1",
        scope_slug="web",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )
    service, *_ = _service(finding_sets=_FakeFindingSets(by_routine={"gardening": [older, newer]}))

    baselines = service.baselines_for(_ROUTINE)

    assert [b.scope_slug for b in baselines] == ["web", "blizzard"]


def test_a_malformed_finding_set_id_raises() -> None:
    finding_set = FindingSet(
        project_id=_PROJECT,
        finding_set_id="fins_not-a-ulid",
        artifact_id="art_1",
        chunk_id="ch_1",
        scope_slug="blizzard",
        routine_name="gardening",
        revisions={},
        measurement=None,
    )
    service, *_ = _service(finding_sets=_FakeFindingSets(by_routine={"gardening": [finding_set]}))

    with pytest.raises(MalformedFindingSetIdError):
        service.baselines_for(_ROUTINE)
