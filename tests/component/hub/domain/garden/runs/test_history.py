"""``GardenRunService`` wired with the real ``GardenRunStore`` — a run's
identity minted through ``routine_run.run`` (not hand-rolled), then delivery/escalation
facts seeded directly the ``tests/component/hub/domain/garden/runs/test_run.py`` shape. Proves the three
acceptance shapes together: a run that delivered, one that delivered an empty list, and
one that escalated before delivering anything all appear in the list; a run's delta
reads back added/observed/gone per delivered set; a delivered set's own
added/observed/gone counts fold only that delivery's facts, zero rather than null for
an absent kind, and stay per-set; and several sets from one run stay separately
grouped in both the list row and the delta."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import insert, select

from tests.support.acts import person
from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    count_queries,
    default_project,
    hub_scoped,
    project_record,
    stamp,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.chunk.model import Chunk, WorkItemAuthor
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.garden.routines import Routine, RoutineAuthoring
from winter_fleet.hub.domain.garden.runs.history import GardenRunService
from winter_fleet.hub.domain.garden.runs.run import RunService
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, ScopeSlug
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.operations.queue import GroupService
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS
from winter_fleet.hub.store import schema as s

_CTX = ChangeContext(actor="operator", door=Door.API)

_AUTHOR = WorkItemAuthor.user("usr_1")
_NOW = datetime(2026, 7, 1, tzinfo=UTC)
_SINCE = datetime(2026, 6, 1, tzinfo=UTC)
_UNTIL = datetime(2026, 8, 1, tzinfo=UTC)


def _default_graph(hub: HubHarness) -> Graph:
    return hub.default_adapter(DefaultGraphService).ensure_default(
        PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml()
    )


def _routine(hub: HubHarness, *, name: str = "gardening", scope: str = "blizzard") -> Routine:
    graph = _default_graph(hub)
    return hub.default_adapter(RoutineAuthoring).create(
        ctx=_CTX,
        name=name,
        graph_name=graph.name,
        default_scope_slug=ScopeSlug.parse(scope),
        default_model=None,
        default_effort=None,
        project=project_record(hub, default_project(hub.engine)),
    )


def _run(hub: HubHarness, routine: Routine) -> str:
    """Mint a real run through `routine_run.run` — a genuine `work_item_runs` row
    joined through a genuine `chunk_work_refs`/`work_items` pointer, not hand-rolled."""
    scope = hub.default_adapter(IReadScopeRepository).get(routine.project_id, routine.default_scope_slug)
    assert scope is not None
    result = hub.default_adapter(RunService).run(
        routine,
        scope=scope,
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )
    hub.promote(result.chunk_id)
    return result.chunk_id


def _seed_delivery(
    hub: HubHarness,
    chunk_id: str,
    finding_set_id: str,
    *,
    artifact_id: str,
    findings: list[dict[str, object]],
    revisions: dict[str, str] | None = None,
    measurement: str | None = None,
    routine_name: str = "gardening",
    produced_at: datetime = _NOW,
) -> None:
    revisions = revisions or {}
    with hub.engine.begin() as conn:
        conn.execute(
            insert(s.artifacts).values(
                stamp(
                    s.artifacts,
                    artifact_id=artifact_id,
                    chunk_id=chunk_id,
                    node_id="nd_1",
                    node_name="deliver",
                    epoch=1,
                    name="findings",
                    kind="asset",
                    data=json.dumps(
                        {"scope": "blizzard", "revisions": revisions, "measurement": measurement, "findings": findings}
                    ),
                    produced_at=produced_at,
                    seq=1,
                )
            )
        )
        conn.execute(
            insert(s.finding_sets).values(
                stamp(
                    s.finding_sets,
                    finding_set_id=finding_set_id,
                    artifact_id=artifact_id,
                    chunk_id=chunk_id,
                    scope_slug="blizzard",
                    routine_name=routine_name,
                    revisions=json.dumps(revisions),
                    measurement=measurement,
                )
            )
        )


def _seed_add_fact(hub: HubHarness, finding_id: str, *, finding_set_id: str | None, at: datetime = _NOW) -> None:
    _seed_finding_fact(hub, finding_id, kind="add", finding_set_id=finding_set_id, at=at)


def _seed_finding_fact(
    hub: HubHarness,
    finding_id: str,
    *,
    kind: str,
    finding_set_id: str | None,
    note: str | None = None,
    at: datetime = _NOW,
) -> None:
    """One `finding_facts` row of any kind, minting `finding_id` first when it doesn't
    already exist — the general-purpose sibling of `_seed_add_fact`, for seeding
    `observed`/`gone`/exit facts too."""
    with hub.engine.begin() as conn:
        if (
            conn.execute(
                hub_scoped(select(s.findings.c.finding_id).where(s.findings.c.finding_id == finding_id))
            ).first()
            is None
        ):
            conn.execute(
                insert(s.findings).values(
                    stamp(
                        s.findings,
                        finding_id=finding_id,
                        routine_name="gardening",
                        scope_slug="blizzard",
                        class_="stale-docstring",
                        locus="a.py:1",
                        summary="s",
                        introduced=None,
                        introduced_at=None,
                    )
                )
            )
        conn.execute(
            insert(s.finding_facts).values(
                stamp(
                    s.finding_facts,
                    finding_id=finding_id,
                    kind=kind,
                    recorded_at=at,
                    note=note,
                    finding_set_id=finding_set_id,
                )
            )
        )


def _seed_escalation(
    hub: HubHarness, chunk_id: str, *, takeover: str = "resume", wrapped: str = "wrapped-resume", at: datetime = _NOW
) -> None:
    with hub.engine.begin() as conn:
        conn.execute(
            insert(s.escalations).values(
                stamp(
                    s.escalations,
                    chunk_id=chunk_id,
                    epoch=1,
                    takeover_command=takeover,
                    wrapped_takeover_command=wrapped,
                    recorded_at=at,
                )
            )
        )


# --------------------------------------------------------------------------- #
# list_runs


def test_a_delivered_run_appears_with_its_finding_set(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=[], revisions={"blizzard": "aaa"})

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    assert row.chunk_id == chunk_id
    assert row.routine_name == "gardening"
    assert row.scope_slug == "blizzard"
    assert row.mode == "full"
    assert row.outcome == ChunkStatus.READY
    assert row.escalation is None
    (delivered,) = row.delivered
    assert delivered.finding_set_id == "fins_1"
    assert delivered.revisions == {"blizzard": "aaa"}
    assert delivered.added_count == 0
    assert delivered.observed_count == 0
    assert delivered.gone_count == 0


def test_a_run_that_delivered_an_empty_list_still_appears_with_its_set(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_empty", artifact_id="art_1", findings=[])

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    (delivered,) = row.delivered
    assert delivered.finding_set_id == "fins_empty"


def test_an_escalated_run_with_no_delivery_still_appears(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_escalation(hub, chunk_id, takeover="cd /ws && mock-claude-code --resume s1")

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    assert row.chunk_id == chunk_id
    assert row.outcome == ChunkStatus.NEEDS_HUMAN
    assert row.delivered == []
    assert row.escalation is not None
    assert row.escalation.takeover_command == "cd /ws && mock-claude-code --resume s1"
    assert row.escalation.wrapped_takeover_command == "wrapped-resume"


def test_every_run_kind_appears_together_in_one_window(tmp_path: Path) -> None:
    """A delivered run, an empty-delivery run, and an escalated run all surface —
    `work_item_runs` is the enumeration source, never `finding_sets` alone."""
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    delivered_chunk = _run(hub, routine)
    _seed_delivery(hub, delivered_chunk, "fins_1", artifact_id="art_1", findings=[])
    empty_chunk = _run(hub, routine)
    _seed_delivery(hub, empty_chunk, "fins_2", artifact_id="art_2", findings=[])
    escalated_chunk = _run(hub, routine)
    _seed_escalation(hub, escalated_chunk)

    rows = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    assert {r.chunk_id for r in rows} == {delivered_chunk, empty_chunk, escalated_chunk}
    by_chunk = {r.chunk_id: r for r in rows}
    assert by_chunk[escalated_chunk].outcome == ChunkStatus.NEEDS_HUMAN
    assert by_chunk[escalated_chunk].delivered == []


def test_a_run_outside_the_window_is_excluded(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    _run(hub, routine)

    rows = hub.default_adapter(GardenRunService).list_runs(
        since=datetime(2020, 1, 1, tzinfo=UTC), until=datetime(2020, 2, 1, tzinfo=UTC)
    )

    assert rows == []


def test_several_finding_sets_from_one_run_stay_separately_grouped_in_the_list(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=[], revisions={"a": "1"})
    _seed_delivery(hub, chunk_id, "fins_2", artifact_id="art_2", findings=[], revisions={"b": "2"})

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    assert {d.finding_set_id for d in row.delivered} == {"fins_1", "fins_2"}


def test_delivered_set_counts_reflect_only_this_deliverys_add_observed_and_gone_facts(tmp_path: Path) -> None:
    """A set with all three kinds present, and one fact of a kind that must never be
    counted: an exit verb (`resolved`) recorded against the same set never surfaces in
    any of the three counts, even when it carries a `finding_set_id`."""
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=[])
    _seed_finding_fact(hub, "fin_1", kind="add", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_2", kind="add", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_3", kind="add", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_4", kind="add", finding_set_id="fins_1")
    for finding_id in ["fin_5", "fin_6"]:
        _seed_finding_fact(hub, finding_id, kind="observed", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_1", kind="gone", finding_set_id="fins_1", note="not found this pass")
    _seed_finding_fact(hub, "fin_2", kind="resolved", finding_set_id="fins_1", note="landed")

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    (delivered,) = row.delivered
    assert delivered.added_count == 4
    assert delivered.observed_count == 2
    assert delivered.gone_count == 1


def test_delivered_set_counts_are_zero_not_null_for_an_absent_kind(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=[])
    _seed_finding_fact(hub, "fin_1", kind="add", finding_set_id="fins_1")

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    (delivered,) = row.delivered
    assert delivered.added_count == 1
    assert delivered.observed_count == 0
    assert delivered.gone_count == 0


def test_delivered_set_counts_stay_per_set_never_merged_across_sets_in_one_run(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=[], revisions={"a": "1"})
    _seed_delivery(hub, chunk_id, "fins_2", artifact_id="art_2", findings=[], revisions={"b": "2"})
    _seed_finding_fact(hub, "fin_1", kind="add", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_2", kind="add", finding_set_id="fins_2")
    _seed_finding_fact(hub, "fin_3", kind="add", finding_set_id="fins_2")
    _seed_finding_fact(hub, "fin_4", kind="observed", finding_set_id="fins_2")

    (row,) = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)

    by_set = {d.finding_set_id: d for d in row.delivered}
    assert by_set["fins_1"].added_count == 1
    assert by_set["fins_1"].observed_count == 0
    assert by_set["fins_2"].added_count == 2
    assert by_set["fins_2"].observed_count == 1


# --------------------------------------------------------------------------- #
# run_delta


def test_run_delta_reads_back_added_observed_and_gone(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    findings: list[dict[str, object]] = [
        {"op": "add", "class": "stale-docstring", "locus": "a.py:1", "summary": "s", "introduced": None},
        {"op": "observed", "id": "fin_seen"},
        {"op": "gone", "id": "fin_missing", "note": "not found this pass"},
    ]
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=findings, revisions={"blizzard": "aaa"})
    _seed_add_fact(hub, "fin_new", finding_set_id="fins_1")
    _seed_finding_fact(hub, "fin_seen", kind="observed", finding_set_id="fins_1")

    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(chunk)

    assert delta is not None
    assert delta.routine_name == "gardening"
    (set_delta,) = delta.sets
    assert set_delta.finding_set_id == "fins_1"
    (added,) = set_delta.added
    assert added.finding_id == "fin_new"
    assert added.class_ == "stale-docstring"
    (observed,) = set_delta.observed
    assert observed.finding_id == "fin_seen"
    # The artifact's observed op names an id and nothing else — these three come from
    # the finding row itself.
    assert observed.class_ == "stale-docstring"
    assert observed.locus == "a.py:1"
    assert observed.summary == "s"
    (gone,) = set_delta.gone
    assert gone.finding_id == "fin_missing"
    assert gone.note == "not found this pass"


def test_an_observed_op_naming_no_finding_row_still_renders_by_id(tmp_path: Path) -> None:
    """The finding an observed op names can be absent from `findings` — the entry keeps
    its id and reports null class/locus/summary rather than dropping out of the group."""
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    findings: list[dict[str, object]] = [{"op": "observed", "id": "fin_ghost"}]
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=findings)

    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(chunk)

    assert delta is not None
    (set_delta,) = delta.sets
    (observed,) = set_delta.observed
    assert observed.finding_id == "fin_ghost"
    assert (observed.class_, observed.locus, observed.summary) == (None, None, None)


def test_an_add_predating_the_finding_set_link_renders_with_no_matched_id(tmp_path: Path) -> None:
    """A set delivered before `finding_facts.finding_set_id` existed still
    renders its add from the artifact, but links to no finding id."""
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    findings: list[dict[str, object]] = [
        {"op": "add", "class": "stale-docstring", "locus": "a.py:1", "summary": "s", "introduced": None}
    ]
    _seed_delivery(hub, chunk_id, "fins_old", artifact_id="art_1", findings=findings)
    # The add's own fact predates the linkage: no `finding_set_id` recorded on it.
    _seed_add_fact(hub, "fin_old", finding_set_id=None)

    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(chunk)

    assert delta is not None
    (set_delta,) = delta.sets
    (added,) = set_delta.added
    assert added.finding_id is None


def test_run_delta_keeps_several_delivered_sets_separately_grouped(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine = _routine(hub)
    chunk_id = _run(hub, routine)
    first: list[dict[str, object]] = [
        {"op": "add", "class": "a", "locus": "a.py:1", "summary": "s1", "introduced": None}
    ]
    second: list[dict[str, object]] = [
        {"op": "add", "class": "b", "locus": "b.py:2", "summary": "s2", "introduced": None}
    ]
    _seed_delivery(hub, chunk_id, "fins_1", artifact_id="art_1", findings=first)
    _seed_add_fact(hub, "fin_1", finding_set_id="fins_1")
    _seed_delivery(hub, chunk_id, "fins_2", artifact_id="art_2", findings=second)
    _seed_add_fact(hub, "fin_2", finding_set_id="fins_2")

    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(chunk)

    assert delta is not None
    assert [s.finding_set_id for s in delta.sets] == ["fins_1", "fins_2"]
    assert [s.added[0].finding_id for s in delta.sets] == ["fin_1", "fin_2"]


def test_run_delta_query_count_does_not_grow_with_delivered_set_count(tmp_path: Path) -> None:
    """`delivered_sets`'s own `add`-finding-id read now happens in one grouped query —
    a run with many delivered sets must not cost more queries than one with few."""
    hub = build_hub(tmp_path)
    routine = _routine(hub)

    few_chunk_id = _run(hub, routine)
    for i in range(2):
        findings: list[dict[str, object]] = [
            {"op": "add", "class": "a", "locus": "a.py:1", "summary": "s", "introduced": None}
        ]
        _seed_delivery(hub, few_chunk_id, f"few_fins_{i}", artifact_id=f"few_art_{i}", findings=findings)
        _seed_add_fact(hub, f"few_fin_{i}", finding_set_id=f"few_fins_{i}")

    many_chunk_id = _run(hub, routine)
    for i in range(8):
        findings: list[dict[str, object]] = [
            {"op": "add", "class": "a", "locus": "a.py:1", "summary": "s", "introduced": None}
        ]
        _seed_delivery(hub, many_chunk_id, f"many_fins_{i}", artifact_id=f"many_art_{i}", findings=findings)
        _seed_add_fact(hub, f"many_fin_{i}", finding_set_id=f"many_fins_{i}")

    few_chunk = hub.default_adapter(IReadChunkRecordRepository).get(few_chunk_id)
    many_chunk = hub.default_adapter(IReadChunkRecordRepository).get(many_chunk_id)
    assert few_chunk is not None and many_chunk is not None

    few_count = count_queries(hub.engine, lambda: hub.default_adapter(GardenRunService).run_delta(few_chunk))
    many_count = count_queries(hub.engine, lambda: hub.default_adapter(GardenRunService).run_delta(many_chunk))
    assert few_count == many_count

    few_delta = hub.default_adapter(GardenRunService).run_delta(few_chunk)
    many_delta = hub.default_adapter(GardenRunService).run_delta(many_chunk)
    assert few_delta is not None and len(few_delta.sets) == 2
    assert many_delta is not None and len(many_delta.sets) == 8


def test_run_delta_is_none_for_a_chunk_with_no_run_identity(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    ghost = Chunk(chunk_id="ch_ghost", graph_id="gr_1", work_refs=[], minted_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert hub.default_adapter(GardenRunService).run_delta(ghost) is None


def test_a_chunk_that_absorbed_another_runs_work_ref_still_reads_its_own_identity(tmp_path: Path) -> None:
    """`GroupService.group` gives the survivor two `chunk_work_refs` rows once both are
    routine runs (`tests/component/hub/domain/observability/test_forge_status.py`'s shape) — it must still read back its own
    run, not the merged one's, without raising `MultipleResultsFound`."""
    hub = build_hub(tmp_path)
    survivor_routine = _routine(hub, name="survivor-routine", scope="blizzard")
    merged_routine = _routine(hub, name="merged-routine", scope="blizzard")
    survivor_id = _run(hub, survivor_routine)
    merged_id = _run(hub, merged_routine)

    hub.default_adapter(GroupService).group(survivor_id, [merged_id], by=person())

    survivor_chunk = hub.default_adapter(IReadChunkRecordRepository).get(survivor_id)
    assert survivor_chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(survivor_chunk)
    assert delta is not None
    assert delta.routine_name == "survivor-routine"

    rows = hub.default_adapter(GardenRunService).list_runs(since=_SINCE, until=_UNTIL)
    by_chunk = {r.chunk_id: r for r in rows}
    assert by_chunk[survivor_id].routine_name == "survivor-routine"


def test_run_delta_answers_every_sets_finding_ids_across_a_batch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)
    hub = build_hub(tmp_path)
    chunk_id = _run(hub, _routine(hub))
    for i in range(5):  # three batches of finding sets under the lowered cap
        findings: list[dict[str, object]] = [
            {"op": "add", "class": "a", "locus": "a.py:1", "summary": "s", "introduced": None}
        ]
        _seed_delivery(hub, chunk_id, f"fins_{i}", artifact_id=f"art_{i}", findings=findings)
        _seed_add_fact(hub, f"fin_{i}", finding_set_id=f"fins_{i}")

    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    delta = hub.default_adapter(GardenRunService).run_delta(chunk)

    assert delta is not None
    assert [(s.finding_set_id, s.added[0].finding_id) for s in delta.sets] == [
        (f"fins_{i}", f"fin_{i}") for i in range(5)
    ]
