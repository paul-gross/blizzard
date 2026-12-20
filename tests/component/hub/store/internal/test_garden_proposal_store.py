"""``GardenProposalStore`` — the garden-proposal repository (component
tier). Migrated-to-head sqlite-on-disk — the ``tests/component/hub/store/internal/test_routine_store.py`` shape."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine

from tests.support.garden_proposal_units import proposal_unit
from tests.support.scaffolding import (
    count_queries,
    count_rows_read,
    default_project,
    default_tenant,
    hub_store_connections,
    migrated_hub_at,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.garden_proposals import (
    GardenProposalClosureKind,
    GardenProposalItemOutcome,
    GardenProposalOrigin,
)
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.garden.findings.model import Finding
from winter_fleet.hub.domain.garden.proposals.model import (
    GardenProposal,
    GardenProposalAuthoring,
    GardenProposalCounts,
    GardenProposalEdit,
    GardenProposalFindingNotLinkedError,
    RoutineProposalState,
)
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.garden_proposal_closure_store import (
    GardenProposalClosureStore,
    insert_garden_proposal_closure_row,
)
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore
from winter_fleet.hub.store.transactions import HubTransactions

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _pass(engine: Engine, proposal_id: str, *, at: datetime = _NOW) -> None:
    store_connections = hub_store_connections(engine)
    with store_connections.write("seed_pass") as conn:
        insert_garden_proposal_closure_row(
            conn,
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.PASSED,
            reason="not worth it",
            closed_by="operator",
            at=at,
            item_outcome=None,
            pointer=None,
        )


def _accept_decline(engine: Engine, proposal_id: str, *, at: datetime = _NOW) -> None:
    store_connections = hub_store_connections(engine)
    with store_connections.write("seed_accept_decline") as conn:
        insert_garden_proposal_closure_row(
            conn,
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=None,
            closed_by="operator",
            at=at,
            item_outcome=GardenProposalItemOutcome.DECLINED,
            pointer=None,
        )


def _accept_mint(engine: Engine, proposal_id: str, *, at: datetime = _NOW) -> None:
    store_connections = hub_store_connections(engine)
    with store_connections.write("seed_accept_mint") as conn:
        insert_garden_proposal_closure_row(
            conn,
            proposal_id=proposal_id,
            closure=GardenProposalClosureKind.ACCEPTED,
            reason=None,
            closed_by="operator",
            at=at,
            item_outcome=GardenProposalItemOutcome.MINTED,
            pointer=WorkRef(source="hub", ref=proposal_id),
        )


def _store_and_engine(tmp_path: Path) -> tuple[GardenProposalStore, Engine]:
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO scopes (scope_id, slug, description, created_at, tenant_id, project_id)"
                " VALUES ('scp_blizzard', 'blizzard', '', :now, :tenant, :project)"
            ),
            {"now": _NOW, "tenant": default_tenant(engine), "project": default_project(engine)},
        )
    store_connections = hub_store_connections(engine)
    findings = FindingStore(store_connections)
    project = default_project(engine)
    findings.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    findings.add(
        "fin_2",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="b.py:2",
        summary="s2",
        introduced=None,
        at=_NOW,
    )
    return GardenProposalStore(store_connections), engine


def _store(tmp_path: Path) -> GardenProposalStore:
    store, _ = _store_and_engine(tmp_path)
    return store


def _sized_store(tmp_path: Path, n: int) -> tuple[GardenProposalStore, Engine]:
    """``n`` proposals, each with its own finding — the fixture a query-count-parity
    test seeds at two different sizes."""
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    findings = FindingStore(hub_store_connections(engine))
    for i in range(n):
        findings.add(
            f"fin_extra_{i}",
            project_id=project,
            routine_name="nightly",
            scope_slug="blizzard",
            class_="stale-docstring",
            locus=f"x{i}.py:1",
            summary=f"s{i}",
            introduced=None,
            at=_NOW,
        )
        store.create(
            f"gprop_extra_{i}",
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            title=f"t{i}",
            body="b",
            findings=[f"fin_extra_{i}"],
            at=_NOW,
        )
    return store, engine


def test_create_then_get_round_trips(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)

    created = store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="Author a docstring standard",
        body="the case",
        findings=["fin_1", "fin_2"],
        at=_NOW,
    )

    fetched = store.get("gprop_1")
    assert fetched == created
    assert fetched is not None
    assert set(fetched.findings) == {"fin_1", "fin_2"}


def test_create_with_no_findings_writes_no_link_rows(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)

    created = store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="t",
        body="b",
        findings=[],
        at=_NOW,
    )

    assert created.findings == []
    fetched = store.get("gprop_1")
    assert fetched is not None
    assert fetched.findings == []
    with engine.begin() as conn:
        count = conn.execute(
            sa.text("SELECT COUNT(*) FROM garden_proposal_findings WHERE proposal_id = 'gprop_1'")
        ).scalar_one()
    assert count == 0


def test_get_unknown_id_is_none(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.get("gprop_ghost") is None


def test_list_all_orders_newest_first(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_old",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="old",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_new",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="new",
        body="b",
        findings=["fin_2"],
        at=_NOW.replace(hour=13),
    )

    ids = [p.proposal_id for p in store.list_all()]

    assert ids == ["gprop_new", "gprop_old"]


def test_list_for_routine_orders_newest_first_and_excludes_other_routines(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_old",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="old",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_new",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="new",
        body="b",
        findings=["fin_2"],
        at=_NOW.replace(hour=13),
    )
    store.create(
        "gprop_other",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="other-routine",
        class_="c",
        title="other",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )

    ids = [p.proposal_id for p in store.list_for_routine(project, "nightly")]

    assert ids == ["gprop_new", "gprop_old"]


def test_list_for_routine_is_empty_for_an_unseen_routine(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )

    assert store.list_for_routine(project, "ghost-routine") == []


def test_open_routine_read_does_not_hydrate_closed_history(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_open",
        project_id=project,
        origin=GardenProposalOrigin.OPERATOR,
        routine_name="nightly",
        created_by="operator",
        class_="c",
        title="open",
        body="body",
        findings=["fin_1"],
        at=_NOW,
    )

    def read_open() -> list[str]:
        return [p.proposal_id for p in store.list_for_routine(project, "nightly", state=RoutineProposalState.OPEN)]

    small_rows = count_rows_read(engine, read_open)
    small_queries = count_queries(engine, read_open)
    for i in range(25):
        proposal_id = f"gprop_closed_{i}"
        store.create(
            proposal_id,
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            title="closed",
            body="large body",
            findings=["fin_1"],
            at=_NOW,
        )
        _pass(engine, proposal_id)
    assert read_open() == ["gprop_open"]
    assert count_rows_read(engine, read_open) == small_rows
    assert count_queries(engine, read_open) == small_queries
    assert len(store.list_for_routine(project, "nightly", state=RoutineProposalState.CLOSED)) == 25
    assert len(store.list_for_routine(project, "nightly")) == 26


def test_counts_by_class_groups_by_routine_and_class(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="t1",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_2",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="t2",
        body="b",
        findings=["fin_2"],
        at=_NOW,
    )
    store.create(
        "gprop_3",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="wontfix",
        title="t3",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_4",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="other-routine",
        class_="fix-the-source",
        title="t4",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )

    rows = store.counts_by_class(since=_NOW - timedelta(hours=1), until=_NOW + timedelta(hours=1))

    assert rows == [
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="fix-the-source",
            open=2,
            passed=0,
            accepted_with_item=0,
            accepted_without_item=0,
        ),
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="wontfix",
            open=1,
            passed=0,
            accepted_with_item=0,
            accepted_without_item=0,
        ),
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="other-routine",
            class_="fix-the-source",
            open=1,
            passed=0,
            accepted_with_item=0,
            accepted_without_item=0,
        ),
    ]
    assert [r.created for r in rows] == [2, 1, 1]


def test_counts_by_class_since_is_inclusive_and_until_is_exclusive(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    since = _NOW
    until = _NOW + timedelta(hours=1)
    store.create(
        "gprop_at_since",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t1",
        body="b",
        findings=["fin_1"],
        at=since,
    )
    store.create(
        "gprop_at_until",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t2",
        body="b",
        findings=["fin_2"],
        at=until,
    )

    rows = store.counts_by_class(since=since, until=until)

    assert rows == [
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            open=1,
            passed=0,
            accepted_with_item=0,
            accepted_without_item=0,
        )
    ]


def test_counts_by_class_splits_minted_and_declined_accepts(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_open",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t1",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_passed",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t2",
        body="b",
        findings=["fin_2"],
        at=_NOW,
    )
    store.create(
        "gprop_minted",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t3",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_declined",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t4",
        body="b",
        findings=["fin_2"],
        at=_NOW,
    )
    _pass(engine, "gprop_passed")
    _accept_mint(engine, "gprop_minted")
    _accept_decline(engine, "gprop_declined")

    rows = store.counts_by_class(since=_NOW - timedelta(hours=1), until=_NOW + timedelta(hours=1))

    assert rows == [
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            open=1,
            passed=1,
            accepted_with_item=1,
            accepted_without_item=1,
        )
    ]
    assert rows[0].created == 4


def test_counts_by_class_is_empty_for_a_routine_with_no_proposals_in_window(tmp_path: Path) -> None:
    store = _store(tmp_path)

    rows = store.counts_by_class(since=_NOW - timedelta(hours=1), until=_NOW + timedelta(hours=1))

    assert rows == []


def test_counts_by_class_routine_name_filter_narrows_to_one_routine(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t1",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    store.create(
        "gprop_2",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="other-routine",
        class_="c",
        title="t2",
        body="b",
        findings=["fin_2"],
        at=_NOW,
    )

    rows = store.counts_by_class(
        since=_NOW - timedelta(hours=1), until=_NOW + timedelta(hours=1), routine_name="nightly"
    )

    assert rows == [
        GardenProposalCounts(
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            open=1,
            passed=0,
            accepted_with_item=0,
            accepted_without_item=0,
        )
    ]


def test_counts_by_class_query_count_is_flat_regardless_of_proposal_count(tmp_path: Path) -> None:
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small, small_engine = _sized_store(tmp_path / "small", 5)
    large, large_engine = _sized_store(tmp_path / "large", 15)  # 3x the small fixture

    since, until = _NOW - timedelta(hours=1), _NOW + timedelta(hours=1)
    small_count = count_queries(small_engine, lambda: small.counts_by_class(since=since, until=until))
    large_count = count_queries(large_engine, lambda: large.counts_by_class(since=since, until=until))

    assert len(small.counts_by_class(since=since, until=until)) > 0
    assert small_count == large_count


def test_two_proposals_with_overlapping_findings_stay_distinguished(tmp_path: Path) -> None:
    """The link table is per-proposal, so two proposals naming an overlapping finding
    never collapse into one row set."""
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t1",
        body="b",
        findings=["fin_1", "fin_2"],
        at=_NOW,
    )
    store.create(
        "gprop_2",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t2",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )

    first, second = store.get("gprop_1"), store.get("gprop_2")
    assert first is not None
    assert second is not None
    assert set(first.findings) == {"fin_1", "fin_2"}
    assert set(second.findings) == {"fin_1"}


def test_list_all_and_list_for_routine_query_count_is_independent_of_proposal_count(tmp_path: Path) -> None:
    (tmp_path / "small").mkdir()
    (tmp_path / "large").mkdir()
    small, small_engine = _sized_store(tmp_path / "small", 3)
    large, large_engine = _sized_store(tmp_path / "large", 9)  # 3x the small fixture

    small_all_count = count_queries(small_engine, small.list_all)
    large_all_count = count_queries(large_engine, large.list_all)
    small_routine_count = count_queries(
        small_engine, lambda: small.list_for_routine(default_project(small_engine), "nightly")
    )
    large_routine_count = count_queries(
        large_engine, lambda: large.list_for_routine(default_project(large_engine), "nightly")
    )

    assert len(small.list_all()) == 3
    assert len(large.list_all()) == 9
    assert small_all_count == large_all_count
    assert small_routine_count == large_routine_count


def test_two_edits_from_the_same_stale_view_each_keep_the_field_they_did_not_name(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    store.create(
        "gprop_1",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="old title",
        body="old body",
        findings=[],
        at=_NOW,
    )

    connections = hub_store_connections(engine)
    with proposal_unit(connections, "gprop_1") as transaction:
        store.edit("gprop_1", GardenProposalEdit(title="new title"), transaction=transaction)
    with proposal_unit(connections, "gprop_1") as transaction:
        store.edit("gprop_1", GardenProposalEdit(body="new body"), transaction=transaction)

    after = store.get("gprop_1")
    assert after is not None
    assert (after.title, after.class_, after.body) == ("new title", "c", "new body")


def test_get_in_a_unit_reads_that_units_own_uncommitted_write(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    store.create(
        "gprop_1",
        project_id=default_project(engine),
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )

    with proposal_unit(hub_store_connections(engine), "gprop_1") as transaction:
        store.detach("gprop_1", ["fin_1"], transaction=transaction)
        inside = store.get("gprop_1", transaction=transaction)

    assert inside is not None
    assert inside.findings == []


def _authoring_and_stale_copy(
    tmp_path: Path,
) -> tuple[GardenProposalAuthoring, GardenProposalStore, GardenProposal, Finding]:
    """An authoring service over the real stores, a copy of ``gprop_1`` read while it still linked ``fin_1`` — which a
    detach has since unlinked — and ``fin_1``."""
    store, engine = _store_and_engine(tmp_path)
    store.create(
        "gprop_1",
        project_id=default_project(engine),
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="c",
        title="t",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )
    stale = store.get("gprop_1")
    assert stale is not None
    connections = hub_store_connections(engine)
    with proposal_unit(connections, "gprop_1") as transaction:
        store.detach("gprop_1", ["fin_1"], transaction=transaction)
    authoring = GardenProposalAuthoring(
        proposals=store,
        closures=GardenProposalClosureStore(connections),
        clock=FixedClock(_NOW),
        transactions=HubTransactions(connections),
    )
    fin_1 = FindingStore(connections).get("fin_1")
    assert fin_1 is not None
    return authoring, store, stale, fin_1


def test_detach_from_a_stale_copy_refuses_a_finding_no_longer_linked(tmp_path: Path) -> None:
    authoring, _, stale, fin_1 = _authoring_and_stale_copy(tmp_path)

    with pytest.raises(GardenProposalFindingNotLinkedError):
        authoring.detach(stale, [fin_1])


def test_attach_from_a_stale_copy_links_a_finding_no_longer_linked(tmp_path: Path) -> None:
    authoring, store, stale, fin_1 = _authoring_and_stale_copy(tmp_path)

    authoring.attach(stale, [fin_1])

    after = store.get("gprop_1")
    assert after is not None
    assert after.findings == ["fin_1"]


def _seed_routine_docket(store: GardenProposalStore, engine: Engine, *, open_count: int, closed_count: int) -> None:
    project = default_project(engine)
    for n in range(open_count + closed_count):
        store.create(
            f"gprop_{n:03d}",
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            title="t",
            body="b",
            findings=["fin_1"],
            at=_NOW + timedelta(minutes=n),
        )
        if n >= open_count:
            _pass(engine, f"gprop_{n:03d}")
    store.create(
        "gprop_other",
        project_id=project,
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="other",
        class_="c",
        title="t",
        body="b",
        findings=["fin_1"],
        at=_NOW,
    )


@pytest.mark.parametrize("state", list(RoutineProposalState))
def test_routine_page_followed_to_its_end_equals_list_for_routine(tmp_path: Path, state: RoutineProposalState) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    _seed_routine_docket(store, engine, open_count=3, closed_count=4)

    collected: list[GardenProposal] = []
    cursor = None
    while True:
        page = store.list_page(limit=2, project_id=project, routine_name="nightly", state=state, cursor=cursor)
        assert len(page.proposals) <= 2
        collected += page.proposals
        cursor = page.next_cursor
        if cursor is None:
            break

    assert collected == store.list_for_routine(project, "nightly", state=state)


def test_routine_page_cost_is_flat_in_closed_proposal_count(tmp_path: Path) -> None:
    measured: list[tuple[int, int]] = []
    for closed in (2, 15):
        (tmp_path / f"c{closed}").mkdir()
        store, engine = _store_and_engine(tmp_path / f"c{closed}")
        project = default_project(engine)
        _seed_routine_docket(store, engine, open_count=3, closed_count=closed)

        def read(store: GardenProposalStore = store, project: str = project) -> object:
            return store.list_page(limit=2, project_id=project, routine_name="nightly", state=RoutineProposalState.ALL)

        measured.append((count_queries(engine, read), count_rows_read(engine, read)))
    assert measured[0] == measured[1]


def test_get_many_equals_get_per_id_and_drops_unknown_ids(tmp_path: Path) -> None:
    store, engine = _store_and_engine(tmp_path)
    project = default_project(engine)
    for proposal_id, findings in (("gprop_1", ["fin_2", "fin_1"]), ("gprop_2", []), ("gprop_3", ["fin_1"])):
        store.create(
            proposal_id,
            project_id=project,
            origin=GardenProposalOrigin.ROUTINE_RUN,
            routine_name="nightly",
            class_="c",
            title=proposal_id,
            body="b",
            findings=findings,
            at=_NOW,
        )

    result = store.get_many(["gprop_1", "gprop_2", "gprop_ghost", "gprop_3"])

    assert set(result) == {"gprop_1", "gprop_2", "gprop_3"}
    for proposal_id, proposal in result.items():
        assert proposal == store.get(proposal_id)
    assert result["gprop_1"].findings == ["fin_1", "fin_2"]
    assert result["gprop_2"].findings == []


def test_get_many_of_no_ids_is_empty(tmp_path: Path) -> None:
    assert _store(tmp_path).get_many([]) == {}


def test_get_many_query_cost_scales_with_batch_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)
    store, engine = _sized_store(tmp_path, 7)
    ids = [f"gprop_extra_{i}" for i in range(7)]

    one = count_queries(engine, lambda: store.get_many(ids[:3]))
    two = count_queries(engine, lambda: store.get_many(ids[:6]))
    three = count_queries(engine, lambda: store.get_many(ids))

    per_batch = two - one
    assert per_batch > 0
    assert three == one + 2 * per_batch
    assert set(store.get_many(ids)) == set(ids)
