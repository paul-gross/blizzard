"""``HubWorkSource`` — the built-in, always-seated work source (component
tier). Its "fetch" is a read of this hub's own durable store, not a forge round-trip;
see ``tests/component/hub/work_sources/internal/test_github_work_source.py`` for the pass-through (GitHub) binding's sibling proof.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert

from tests.support.acts import RecordedActs, person
from tests.support.chunk_stores import ChunkStores
from tests.support.chunk_units import chunk_unit
from tests.support.scaffolding import (
    chunk_stores,
    default_project,
    hub_store_connections,
    migrate_to,
    seed_chunk_record,
    seed_graph,
    seed_work_item,
    stamp,
)
from tests.support.work_item_units import close_item
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.work_items import WorkItemClosure, WorkItemPriority
from winter_fleet.hub.auth.errors import RepoErrorFactory
from winter_fleet.hub.auth.internal.user_repository import UserRepository
from winter_fleet.hub.auth.models import User
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import Chunk, WorkItemAuthor, WorkRef
from winter_fleet.hub.domain.chunk.ports.dependencies import DEPENDENCIES_LOCK
from winter_fleet.hub.domain.chunk.ports.work_sources import WorkItemGoneError
from winter_fleet.hub.domain.garden.findings.model import FindingExitService
from winter_fleet.hub.domain.garden.proposals.resolution import GardenProposalDeliveryResolution
from winter_fleet.hub.domain.graph.model import Graph
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.operations.delete import DeleteService
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.domain.urgency.services import TenantDefault
from winter_fleet.hub.domain.work_items.editing import (
    WithdrawalLostToClosure,
    WorkItemEditService,
    WorkItemHeldByDependents,
    WorkItemHeldByLiveChunk,
)
from winter_fleet.hub.domain.work_items.model import WorkItemEdit, WorkItemFieldBlank, WorkItemNotEditable
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingStore
from winter_fleet.hub.store.internal.garden_proposal_closure_store import GardenProposalClosureStore
from winter_fleet.hub.store.internal.garden_proposal_store import GardenProposalStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.transactions import HubTransactions
from winter_fleet.hub.work_sources.editor import WorkItemRefUnknownError
from winter_fleet.hub.work_sources.internal.hub_work_source import HubWorkSource
from winter_fleet.hub.work_sources.source import WorkSourceError

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _source(tmp_path: Path) -> tuple[HubWorkSource, WorkItemStore, ChunkStores, UserRepository, Engine, FixedClock]:
    _, engine = migrate_to(tmp_path, "head")
    store = hub_store_connections(engine)
    items = WorkItemStore(store)
    clock = FixedClock(_T0)
    chunks = chunk_stores(engine, clock)
    delete = DeleteService(
        items=items,
        clock=clock,
        facts=chunks.facts,
        record=chunks.record,
        dependencies=chunks.dependencies,
        transactions=HubTransactions(store),
        acts=RecordedActs(),
    )
    edits = WorkItemEditService(
        items=items,
        work_refs=LiveHolderReads(work_refs=chunks.work_refs, facts=chunks.facts),
        record=chunks.record,
        chunks=chunks.record,
        facts=chunks.facts,
        clock=clock,
        delete=delete,
        default=TenantDefault(settings=TenantSettingsStore(store), urgencies=UrgencyStore(store)),
        transactions=HubTransactions(store),
        acts=RecordedActs(),
    )
    users = UserRepository(store, RepoErrorFactory(get_logger("tests.test_hub_work_source")))
    resolution = GardenProposalDeliveryResolution(
        closures=GardenProposalClosureStore(store),
        proposals=GardenProposalStore(store),
        findings=FindingStore(store),
        exits=FindingExitService(repo=FindingStore(store), clock=clock, transactions=HubTransactions(store)),
    )
    return HubWorkSource(items, edits, users, resolution), items, chunks, users, engine, clock


def _user(users: UserRepository, *, username: str) -> User:
    user = User(
        user_id=Id.mint_at(IdPrefix.USER, _T0).value,
        username=username,
        display_name=username,
        email=None,
        created_at=_T0,
    )
    users.create(user)
    return user


def _graph(engine: Engine) -> Graph:
    """A minimal graph a minted chunk can pin to — a seeded row for the FK,
    ``create``'s own ``graph`` parameter needing only the id."""
    with engine.begin() as conn:
        seed_graph(conn, "gr_1", at=_T0)
    return Graph(graph_id="gr_1", name="g", entry_node_id="nd_1", nodes=[], edges=[], created_at=_T0)


def test_parse_claims_the_reserved_colon_token_form(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    pointer = source.parse("hub:42")
    assert pointer == WorkRef(source="hub", ref="42")


def test_parse_rejects_a_token_shaped_for_another_source(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    assert source.parse("widget:42") is None
    assert source.parse("hub#42") is None
    assert source.parse("no-separator") is None


def test_label_renders_the_reserved_name_colon_ref(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    assert source.label(WorkRef(source="hub", ref="42")) == "hub:42"


def test_forge_reference_is_always_none(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    assert source.forge_reference(WorkRef(source="hub", ref="42")) is None


def test_fetch_reads_an_open_item_s_title_and_body(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        title="widget is broken",
        body="steps to repro",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )

    item = source.fetch(WorkRef(source="hub", ref=created.ref))

    assert item.title == "widget is broken"
    assert item.body == "steps to repro"
    assert item.comments == []


def test_fetch_resolves_a_user_author_s_login(tmp_path: Path) -> None:
    """The one place a bare ``user_id`` is ever resolved to a login."""
    source, _, _, users, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    user = _user(users, username="alice")
    created = seed_work_item(
        hub_store_connections(engine), graph_id=graph.graph_id, author=WorkItemAuthor.user(user.user_id), at=_T0
    )

    item = source.fetch(WorkRef(source="hub", ref=created.ref))

    assert item.author is not None
    assert item.author.kind == "user"
    assert item.author.user_id == user.user_id
    assert item.author.login == "alice"


def test_fetch_names_a_fleet_author_s_runner_chunk_and_node(tmp_path: Path) -> None:
    """No route mints a fleet author — proven from a directly-seeded store row."""
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    author = WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_proposer", node_name="triage")
    created = seed_work_item(hub_store_connections(engine), graph_id=graph.graph_id, author=author, at=_T0)

    item = source.fetch(WorkRef(source="hub", ref=created.ref))

    assert item.author is not None
    assert item.author.kind == "fleet"
    assert item.author.runner_id == "runner-local"
    assert item.author.chunk_id == "ch_proposer"
    assert item.author.node_name == "triage"
    assert item.author.user_id is None
    assert item.author.login is None


def test_fetch_carries_an_absent_stated_priority_through(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        at=_T0,
    )

    item = source.fetch(WorkRef(source="hub", ref=created.ref))

    assert item.stated_priority is None


def test_fetch_carries_a_set_stated_priority_through(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=WorkItemPriority.HIGH.value,
        at=_T0,
    )

    item = source.fetch(WorkRef(source="hub", ref=created.ref))

    assert item.stated_priority == "high"


def test_fetch_an_unknown_ref_raises(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    with pytest.raises(WorkSourceError):
        source.fetch(WorkRef(source="hub", ref="999"))


def test_fetch_a_withdrawn_ref_raises(tmp_path: Path) -> None:
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    close_item(items, "hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=_T0)

    with pytest.raises(WorkSourceError):
        source.fetch(WorkRef(source="hub", ref=created.ref))


def test_fetch_a_delivered_ref_still_resolves(tmp_path: Path) -> None:
    """A closed-by-delivery item stays fetchable — only ``withdrawn`` is unresolvable."""
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    close_item(items, "hub", created.ref, closure=WorkItemClosure.DELIVERED, at=_T0)

    item = source.fetch(WorkRef(source="hub", ref=created.ref))
    assert item.body == "b"


def test_web_url_formats_the_caller_supplied_live_holder_as_a_board_chunk_link(tmp_path: Path) -> None:
    """The caller supplies ``live_holder``; this proves only formatting."""
    source, _, _, _, _, _ = _source(tmp_path)
    pointer = WorkRef(source="hub", ref="1")

    assert source.web_url(pointer, live_holder="ch_1") == "/board/chunk/ch_1"


def test_web_url_is_none_when_no_live_holder_is_supplied(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    assert source.web_url(WorkRef(source="hub", ref="1"), live_holder=None) is None


# --------------------------------------------------------------------------- #
# IWorkEditor — list/get/create/edit/withdraw


def test_list_and_get_answer_the_full_record_for_open_and_withdrawn_items(tmp_path: Path) -> None:
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    open_item = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        title="open",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    withdrawn = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        title="withdrawn",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    close_item(items, "hub", withdrawn.ref, closure=WorkItemClosure.WITHDRAWN, at=_T0)

    listed = source.list()

    assert {item.work_item_id for item in listed} == {open_item.work_item_id, withdrawn.work_item_id}
    assert source.get(WorkRef(source="hub", ref=open_item.ref)).title == "open"
    assert source.get(WorkRef(source="hub", ref=withdrawn.ref)).closure == WorkItemClosure.WITHDRAWN


def test_get_edit_and_withdraw_of_an_unallocated_ref_raise_not_found(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)
    pointer = WorkRef(source="hub", ref="999")

    with pytest.raises(WorkItemRefUnknownError):
        source.get(pointer)
    with pytest.raises(WorkItemRefUnknownError):
        source.edit(pointer, WorkItemEdit(title="t", body="b", stated_priority=None), by=person())
    with pytest.raises(WorkItemRefUnknownError):
        source.withdraw(pointer, by=person("operator"))


def test_create_allocates_an_open_item(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)

    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=WorkItemPriority.HIGH,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )

    assert created.item.title == "t"
    assert created.item.closure is None
    assert source.get(WorkRef(source="hub", ref=created.item.ref)) == created.item


def test_create_mints_a_not_ready_chunk_pinned_to_the_graph_and_holding_the_ref(tmp_path: Path) -> None:
    """The composite write's own claim: one chunk, on the passed graph,
    holding exactly the pointer creation just allocated."""
    source, _, chunks, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)

    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=graph,
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )

    chunk = chunks.record.get(created.chunk_id)
    assert chunk is not None
    assert chunk.graph_id == graph.graph_id
    assert chunk.work_refs == [WorkRef(source="hub", ref=created.item.ref)]
    facts = chunks.facts.load_facts(created.chunk_id)
    assert facts is not None
    assert facts.status().value == "not_ready"


def test_edit_replaces_fields_and_stamps_edited_at_leaving_created_at_and_ref(tmp_path: Path) -> None:
    source, _, _, _, engine, clock = _source(tmp_path)
    created = source.create(
        title="before",
        body="before",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    clock.advance(timedelta(days=1))

    edited = source.edit(
        pointer, WorkItemEdit(title="after", body="after", stated_priority=WorkItemPriority.HIGH), by=person()
    )

    assert edited.title == "after"
    assert edited.body == "after"
    assert edited.stated_priority == "high"
    assert edited.edited_at == clock.instant
    assert edited.created_at == created.item.created_at
    assert edited.ref == created.item.ref


def test_an_empty_edit_changes_nothing(tmp_path: Path) -> None:
    source, _, _, _, engine, clock = _source(tmp_path)
    created = source.create(
        title="title",
        body="body",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=WorkItemPriority.HIGH,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    clock.advance(timedelta(days=1))

    assert source.edit(pointer, WorkItemEdit(), by=person()) == created.item


def test_withdraw_sets_the_withdrawn_closure(tmp_path: Path) -> None:
    source, _, chunks, _, engine, _ = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    with chunk_unit(hub_store_connections(engine), [created.chunk_id]) as tx:
        chunks.lifecycle.record_stop(created.chunk_id, by="operator", at=_T0, waiting=(), transaction=tx)

    withdrawn = source.withdraw(WorkRef(source="hub", ref=created.item.ref), by=person("operator"))

    assert withdrawn.item.closure == WorkItemClosure.WITHDRAWN
    assert withdrawn.item.closed_at is not None
    assert withdrawn.deleted_chunk_id is None  # a live-until-just-now holder is not deleted


def test_edit_and_withdraw_of_a_closed_item_are_refused(tmp_path: Path) -> None:
    source, _, chunks, _, engine, _ = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    with chunk_unit(hub_store_connections(engine), [created.chunk_id]) as tx:
        chunks.lifecycle.record_stop(created.chunk_id, by="operator", at=_T0, waiting=(), transaction=tx)
    source.withdraw(pointer, by=person("operator"))

    with pytest.raises(WorkItemNotEditable):
        source.edit(pointer, WorkItemEdit(title="t2", body="b2", stated_priority=None), by=person())
    with pytest.raises(WorkItemNotEditable):
        source.withdraw(pointer, by=person("operator"))


def test_withdraw_deletes_an_unacquired_holder_and_withdraws_the_item(tmp_path: Path) -> None:
    """A not_ready holder is unacquired, not genuinely live — withdraw
    deletes it rather than refusing. Creation itself mints the holder.
    The cascade attributes the delete to the same actor the withdrawal itself carries."""
    source, _, chunks, _, engine, _ = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)

    withdrawn = source.withdraw(pointer, by=person("alice"))

    assert withdrawn.item.closure == WorkItemClosure.WITHDRAWN
    assert withdrawn.deleted_chunk_id == created.chunk_id
    assert withdrawn.deleted_chunk_status == "not_ready"
    assert withdrawn.deleted_chunk_fact_id is not None
    assert chunks.record.get(created.chunk_id) is None  # deleted along with the withdrawal


def test_withdraw_of_an_item_the_cascade_already_closed_is_refused(tmp_path: Path) -> None:
    """A second withdrawal after the delete cascade already closed ``item`` is refused by
    the item's own verb table — withdraw is legal only from open — so no second write
    (idempotent-by-guard)."""
    source, _, _, _, engine, _ = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    source.withdraw(pointer, by=person("operator"))  # cascades: deletes the unacquired holder too

    with pytest.raises(WorkItemNotEditable):
        source.withdraw(pointer, by=person("operator"))


def test_withdraw_is_refused_while_an_acquired_chunk_holds_the_ref(tmp_path: Path) -> None:
    """A claimed (running) holder is genuinely acquired — outside
    ``PRE_CLAIM_STATUSES`` — so withdraw still refuses it exactly as before."""
    source, _, chunks, _, engine, clock = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    with chunk_unit(hub_store_connections(engine), [created.chunk_id]) as tx:
        chunks.route.record_route(
            Route(
                chunk_id=created.chunk_id,
                runner_id="r1",
                workspace_id="w1",
                environment_ids=[],
                created_at=clock.instant,
            ),
            token_hash="deadbeef",
            at=clock.instant,
            transaction=tx,
            step_node_id=None,
        )

    with pytest.raises(WorkItemHeldByLiveChunk) as excinfo:
        source.withdraw(pointer, by=person("operator"))
    assert excinfo.value.chunk_id == created.chunk_id


def test_withdraw_is_refused_while_the_unacquired_holder_is_a_standing_prerequisite(tmp_path: Path) -> None:
    """``chunk.md`` §Deletion: withdrawal is refused wherever deleting the holder would
    be — including an unacquired holder standing as another chunk's prerequisite, not
    just the live-holder case above."""
    source, _, chunks, _, engine, clock = _source(tmp_path)
    graph = _graph(engine)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=graph,
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    # The holder is left unacquired (no route recorded) — the cascade reaches
    # `DeleteService.delete`, not the live-holder refusal.
    dependent = Chunk(chunk_id="ch_dependent", graph_id=graph.graph_id, work_refs=[], minted_at=clock.instant)
    seed_chunk_record(chunks, dependent)
    with chunk_unit(
        hub_store_connections(engine), [dependent.chunk_id, created.chunk_id], keys=[DEPENDENCIES_LOCK]
    ) as tx:
        chunks.dependencies.declare(
            dependent.chunk_id, created.chunk_id, by="operator", at=clock.instant, transaction=tx
        )

    with pytest.raises(WorkItemHeldByDependents) as excinfo:
        source.withdraw(pointer, by=person("operator"))
    assert excinfo.value.chunk_id == created.chunk_id
    assert excinfo.value.dependent_chunk_ids == [dependent.chunk_id]


def test_withdraw_succeeds_once_the_holding_chunk_is_no_longer_live(tmp_path: Path) -> None:
    source, _, chunks, _, engine, _ = _source(tmp_path)
    created = source.create(
        title="t",
        body="b",
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        stated_priority=None,
        graph=_graph(engine),
        project_id=ProjectId(default_project(engine)),
        by=person(),
    )
    pointer = WorkRef(source="hub", ref=created.item.ref)
    with chunk_unit(hub_store_connections(engine), [created.chunk_id]) as tx:
        chunks.lifecycle.record_stop(created.chunk_id, by="operator", at=_T0, waiting=(), transaction=tx)

    withdrawn = source.withdraw(pointer, by=person("operator"))

    assert withdrawn.item.closure == WorkItemClosure.WITHDRAWN
    assert withdrawn.deleted_chunk_id is None  # a terminal holder is unaffected either way


# --------------------------------------------------------------------------- #
# IWorkCloser — the built-in hub source needs no `close = true` opt-in


def test_close_marks_an_open_item_delivered(tmp_path: Path) -> None:
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)

    source.close(pointer, trace=None)

    row = items.get("hub", created.ref)
    assert row is not None
    assert row.closure is WorkItemClosure.DELIVERED
    assert row.closed_at is not None


def test_close_is_idempotent_on_an_already_delivered_item(tmp_path: Path) -> None:
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)

    source.close(pointer, trace=None)
    source.close(pointer, trace=None)  # must not raise — a clean no-op re-close

    row = items.get("hub", created.ref)
    assert row is not None
    assert row.closure is WorkItemClosure.DELIVERED


def test_close_a_missing_ref_raises_work_item_gone(tmp_path: Path) -> None:
    source, _, _, _, _, _ = _source(tmp_path)

    with pytest.raises(WorkItemGoneError):
        source.close(WorkRef(source="hub", ref="999"), trace=None)


def test_close_leaves_a_withdrawn_item_withdrawn(tmp_path: Path) -> None:
    """A withdrawn item is never overwritten to ``delivered`` — the store's own
    ``closed_at IS NULL`` guard, not a branch in :meth:`HubWorkSource.close`."""
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    close_item(items, "hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=_T0)
    pointer = WorkRef(source="hub", ref=created.ref)

    source.close(pointer, trace=None)  # must not raise, must not flip the closure

    row = items.get("hub", created.ref)
    assert row is not None
    assert row.closure is WorkItemClosure.WITHDRAWN


# --------------------------------------------------------------------------- #
# close()'s garden-proposal delivery resolution


def _seed_accepted_proposal(engine: Engine, *, pointer: WorkRef, finding_id: str = "fin_1") -> str:
    """A finding, a proposal naming it, and the accepted-minted closure pointing at
    `pointer` — the shape `close()` must resolve through. Returns the proposal id."""
    store = hub_store_connections(engine)
    with engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="blizzard", description="", created_at=_T0)))
    FindingStore(store).add(
        finding_id,
        project_id=default_project(engine),
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s",
        introduced=None,
        at=_T0,
    )
    proposal_id = "gprop_1"
    GardenProposalStore(store).create(
        proposal_id,
        project_id=default_project(engine),
        origin=GardenProposalOrigin.ROUTINE_RUN,
        routine_name="nightly",
        class_="fix-the-source",
        title="t",
        body="b",
        findings=[finding_id],
        at=_T0,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(s.garden_proposal_closures).values(
                stamp(
                    s.garden_proposal_closures,
                    proposal_id=proposal_id,
                    closure="accepted",
                    reason=None,
                    closed_by="u_1",
                    closed_at=_T0,
                    item_outcome="minted",
                    source=pointer.source,
                    ref=pointer.ref,
                )
            )
        )
    return proposal_id


def test_close_delivers_the_accepted_proposals_live_finding_attributed_to_it(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)
    proposal_id = _seed_accepted_proposal(engine, pointer=pointer)

    source.close(pointer, trace=None)

    finding = FindingStore(hub_store_connections(engine)).get("fin_1")
    assert finding is not None
    assert finding.state == "delivered"
    with engine.connect() as conn:
        fact = conn.execute(
            hub_store_connections(engine)
            .select(s.finding_facts)
            .where(s.finding_facts.c.finding_id == "fin_1", s.finding_facts.c.kind == "delivered")
        ).one()
    assert fact.proposal_id == proposal_id
    assert fact.actor == "u_1"


def test_close_of_a_withdrawn_item_still_delivers_the_accepted_proposals_live_finding(tmp_path: Path) -> None:
    """The withdrawn closure stays withdrawn, but `close()` goes on to resolve the findings
    the accepted minting proposal answers — the no-op on the item must not end the call."""
    source, items, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    close_item(items, "hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=_T0)
    pointer = WorkRef(source="hub", ref=created.ref)
    proposal_id = _seed_accepted_proposal(engine, pointer=pointer)

    source.close(pointer, trace=None)

    row = items.get("hub", created.ref)
    assert row is not None
    assert row.closure is WorkItemClosure.WITHDRAWN
    finding = FindingStore(hub_store_connections(engine)).get("fin_1")
    assert finding is not None
    assert finding.state == "delivered"
    with engine.connect() as conn:
        fact = conn.execute(
            hub_store_connections(engine)
            .select(s.finding_facts)
            .where(s.finding_facts.c.finding_id == "fin_1", s.finding_facts.c.kind == "delivered")
        ).one()
    assert fact.proposal_id == proposal_id


def test_close_run_twice_appends_only_one_delivery(tmp_path: Path) -> None:
    """`close()` is safe to repeat — a redelivered close-intent drain sweep, or any
    other retry, must not append a second `delivered` fact."""
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)
    _seed_accepted_proposal(engine, pointer=pointer)

    source.close(pointer, trace=None)
    source.close(pointer, trace=None)

    with engine.connect() as conn:
        facts = conn.execute(
            hub_store_connections(engine).select(s.finding_facts).where(s.finding_facts.c.finding_id == "fin_1")
        ).all()
    assert [f.kind for f in facts] == ["add", "delivered"]


def test_close_never_redelivers_a_proposal_a_legacy_resolved_fact_already_closed(tmp_path: Path) -> None:
    """A proposal delivered before `delivered` existed left a `resolved` fact carrying
    its `proposal_id` — `has_delivery_for_proposal` must still gate on it, or a reopened
    finding gets silently redelivered by a later, unrelated retry."""
    source, _, _, _, engine, _ = _source(tmp_path)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)
    proposal_id = _seed_accepted_proposal(engine, pointer=pointer)
    with engine.begin() as conn:
        conn.execute(
            insert(s.finding_facts).values(
                stamp(s.finding_facts, finding_id="fin_1", kind="resolved", recorded_at=_T0, proposal_id=proposal_id)
            )
        )
        conn.execute(
            insert(s.finding_facts).values(stamp(s.finding_facts, finding_id="fin_1", kind="observed", recorded_at=_T0))
        )

    source.close(pointer, trace=None)

    finding = FindingStore(hub_store_connections(engine)).get("fin_1")
    assert finding is not None
    assert finding.state == "live"
    with engine.connect() as conn:
        delivered = conn.execute(
            hub_store_connections(engine)
            .select(s.finding_facts)
            .where(s.finding_facts.c.finding_id == "fin_1", s.finding_facts.c.kind == "delivered")
        ).all()
    assert delivered == []


def test_close_with_no_garden_proposal_behind_it_leaves_findings_untouched(tmp_path: Path) -> None:
    source, _, _, _, engine, _ = _source(tmp_path)
    project = default_project(engine)
    graph = _graph(engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=graph.graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    pointer = WorkRef(source="hub", ref=created.ref)
    # A finding exists, but no proposal or closure names this item at all.
    with engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug="blizzard", description="", created_at=_T0)))
    FindingStore(hub_store_connections(engine)).add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s",
        introduced=None,
        at=_T0,
    )

    source.close(pointer, trace=None)  # must not raise

    finding = FindingStore(hub_store_connections(engine)).get("fin_1")
    assert finding is not None
    assert finding.state == "live"


# --------------------------------------------------------------------------- #
# Lost write races and closed-item verbs


def _edits(items: WorkItemStore, chunks: ChunkStores, clock: FixedClock, engine: Engine) -> WorkItemEditService:
    """The write half on its own, to hand it a record read before a racing write."""
    delete = DeleteService(
        items=items,
        clock=clock,
        facts=chunks.facts,
        record=chunks.record,
        dependencies=chunks.dependencies,
        transactions=HubTransactions(hub_store_connections(engine)),
        acts=RecordedActs(),
    )
    store = hub_store_connections(engine)
    return WorkItemEditService(
        items=items,
        work_refs=LiveHolderReads(work_refs=chunks.work_refs, facts=chunks.facts),
        record=chunks.record,
        chunks=chunks.record,
        facts=chunks.facts,
        clock=clock,
        delete=delete,
        default=TenantDefault(settings=TenantSettingsStore(store), urgencies=UrgencyStore(store)),
        transactions=HubTransactions(store),
        acts=RecordedActs(),
    )


def test_withdraw_racing_a_delivery_is_refused_naming_the_closure_that_won(tmp_path: Path) -> None:
    """The item reads open with no live holder, then a delivery closes it before the withdrawal's own write,
    which the store's ``closed_at IS NULL`` guard turns into nothing written: the
    withdrawal is refused, never answered with the delivered record."""
    _, items, chunks, _, engine, clock = _source(tmp_path)
    edits = _edits(items, chunks, clock, engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=_graph(engine).graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    with chunk_unit(hub_store_connections(engine), [f"ch_{created.ref}"]) as tx:
        chunks.lifecycle.record_stop(f"ch_{created.ref}", by="operator", at=_T0, waiting=(), transaction=tx)
    stale = items.get("hub", created.ref)
    assert stale is not None and stale.closure is None
    close_item(items, "hub", created.ref, closure=WorkItemClosure.DELIVERED, at=_T0)

    with pytest.raises(WorkItemNotEditable) as caught:
        edits.withdraw(stale, by=person("operator"))

    assert caught.value.closure is WorkItemClosure.DELIVERED
    row = items.get("hub", created.ref)
    assert row is not None and row.closure is WorkItemClosure.DELIVERED


def test_withdraw_racing_a_delivery_past_an_unacquired_holder_is_refused_after_deleting_it(tmp_path: Path) -> None:
    """The item reads open, then a delivery closes it before the cascade deletes the unacquired holder:
    the deletion stands, but the withdrawal is refused naming the closure that won, carrying the deletion's facts."""
    _, items, chunks, _, engine, clock = _source(tmp_path)
    edits = _edits(items, chunks, clock, engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=_graph(engine).graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    holder = f"ch_{created.ref}"
    stale = items.get("hub", created.ref)
    assert stale is not None and stale.closure is None
    close_item(items, "hub", created.ref, closure=WorkItemClosure.DELIVERED, at=_T0)

    with pytest.raises(WorkItemNotEditable) as caught:
        edits.withdraw(stale, by=person("operator"))

    assert caught.value.closure is WorkItemClosure.DELIVERED
    assert isinstance(caught.value, WithdrawalLostToClosure)
    assert caught.value.deletion.deleted_chunk_id == holder
    assert caught.value.deletion.deleted_chunk_fact_id is not None
    assert chunks.record.get(holder) is None
    row = items.get("hub", created.ref)
    assert row is not None and row.closure is WorkItemClosure.DELIVERED


def test_deliver_of_a_withdrawn_item_writes_nothing_and_keeps_it_withdrawn(tmp_path: Path) -> None:
    """Deliver from withdrawn is a declared no-op: the closure stands and no write is made."""
    _, items, chunks, _, engine, clock = _source(tmp_path)
    edits = _edits(items, chunks, clock, engine)
    created = seed_work_item(
        hub_store_connections(engine),
        graph_id=_graph(engine).graph_id,
        author=WorkItemAuthor.fleet(runner_id="runner-local", chunk_id="ch_seed", node_name="triage"),
        at=_T0,
    )
    withdrawn = close_item(items, "hub", created.ref, closure=WorkItemClosure.WITHDRAWN, at=_T0)

    assert edits.deliver(withdrawn) == withdrawn
    assert items.get("hub", created.ref) == withdrawn


@pytest.mark.parametrize(("title", "body", "field_name"), [(" ", "b", "title"), ("t", "", "body")])
def test_every_minting_door_refuses_a_blank_title_or_body(
    tmp_path: Path, title: str, body: str, field_name: str
) -> None:
    """The operator create and the garden accept's mint draft both hold the item's non-blank text invariant, before any ref is allocated."""
    _, items, chunks, _, engine, clock = _source(tmp_path)
    edits = _edits(items, chunks, clock, engine)
    graph = _graph(engine)
    author = WorkItemAuthor.user("u_1")

    with pytest.raises(WorkItemFieldBlank) as created:
        edits.create(
            source="hub",
            title=title,
            body=body,
            author=author,
            stated_priority=None,
            graph=graph,
            project_id=ProjectId(default_project(engine)),
            by=person(),
        )
    with pytest.raises(WorkItemFieldBlank) as accepted:
        edits.draft_mint(
            RESERVED_HUB_SOURCE_NAME, title=title, body=body, graph=graph, project_id=ProjectId(default_project(engine))
        )

    assert {created.value.field_name, accepted.value.field_name} == {field_name}
    assert items.list("hub", limit=10) == []
