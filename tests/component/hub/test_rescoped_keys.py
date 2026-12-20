"""Natural keys rescoped to the tenant (component tier, over a store migrated to head holding two tenants).

Every uniqueness rule a tenant can observe is unique per tenant: each rescoped key accepts the same natural value
in two tenants and still refuses a duplicate within one. Through the adapters, two tenants each configure a secret,
work source and repository of one name and coordinate; each tenant's built-in ``hub`` source numbers from 1; two
tenants lock one graph name and one work ref, each on its own lock row; and a runner-minted question id reused in
another tenant is a different question, answered and delivered on its own."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from tests.support.chunk_units import chunk_unit as locked_unit
from tests.support.scaffolding import (
    chunk_unit,
    default_project,
    default_tenant,
    hub_scoped,
    migrated_hub_at,
    scoped_connections,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.foundation.store.utc import UtcDateTime
from winter_fleet.hub.domain.chunk.model import AnswerOutcome, WorkRef
from winter_fleet.hub.domain.chunk.ports.work_refs import work_ref_lock
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.config.credential_resolution import CredentialChoice, token_credential_draft
from winter_fleet.hub.domain.config.credentials import CredentialSlugTaken
from winter_fleet.hub.domain.config.forge_resolution import ForgeChoice
from winter_fleet.hub.domain.config.forges import GITHUB_API_BASE, ForgeFields, ForgeKindOffers
from winter_fleet.hub.domain.config.repositories import RepositoryCoordinateTaken, RepositoryDraft, RepositorySlugTaken
from winter_fleet.hub.domain.config.secrets import SecretAlreadyExists, SecretName
from winter_fleet.hub.domain.config.work_sources import WorkSourceDraft, WorkSourceLocatorTaken, WorkSourceSlugTaken
from winter_fleet.hub.domain.graph.model import graph_name_lock
from winter_fleet.hub.domain.kernel.locks import LockNamespace
from winter_fleet.hub.secrets import hub_key_provider
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.internal.chunk_questions_store import ChunkQuestionsStore
from winter_fleet.hub.store.internal.config_apply_store import ConfigApplyStore
from winter_fleet.hub.store.internal.config_import_store import ConfigImportStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.credential_referrers import CredentialReferrersStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.forge_referrers import ForgeReferrersStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.secret_referrers import SecretReferrersStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.work_item_store import WorkItemStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.scoped import is_project_keyed
from winter_fleet.hub.store.transactions import HubTransactions
from winter_fleet.hub.tenancy import TenantId

_AT = datetime(2026, 10, 8, 12, 0, 0, tzinfo=UTC)
_SECOND = TenantId("ten_01KTENANTKEYSSECOND000000")
_CLI = ChangeContext(actor="alice", door=Door.CLI)
_SOURCE = WorkSourceDraft(provider="github", locator="acme/demo", annotate=False)
_REPO = RepositoryDraft(owner="acme", repo="demo", base_branch="master")


@dataclass(frozen=True)
class _Tenants:
    engine: Engine
    first: TenantId
    second: TenantId
    tmp_path: Path


@pytest.fixture
def tenants(tmp_path: Path) -> _Tenants:
    """A store migrated to head: its carried-over tenant, plus a second tenant registered beside it, each
    holding one project."""
    db_url = f"sqlite:///{tmp_path / 'hub.db'}"
    migrated_hub_at(db_url)
    engine = create_engine_from_url(db_url)
    first = default_tenant(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(schema.tenants).values(tenant_id=_SECOND, name="second", created_at=_AT, created_by="usr_test")
        )
        conn.execute(
            sa.insert(schema.projects).values(
                project_id="proj_second",
                tenant_id=_SECOND,
                slug="default",
                name="Default",
                description="",
                color="red",
                revision=1,
                created_at=_AT,
            )
        )
    return _Tenants(engine=engine, first=first, second=_SECOND, tmp_path=tmp_path)


def _filler(column: sa.Column[Any], n: int) -> object:
    """A value for a required column the key under test does not name — distinct per row ``n``, so the
    only value two rows share is the key's."""
    if isinstance(column.type, UtcDateTime):
        return _AT
    if isinstance(column.type, sa.Boolean):
        return False
    if isinstance(column.type, sa.Integer):
        return n
    return f"{column.name}-{n}"


def _row(table: sa.Table, key: Mapping[str, object], n: int) -> dict[str, object]:
    """A row of ``table`` holding ``key`` and a filler in every other column a row must carry; the scoped
    insert stamps ``tenant_id``, and :func:`_insert` names the tenant's only project."""
    required = (
        c
        for c in table.c
        if c.name not in ("tenant_id", "project_id")
        and not c.nullable
        and c.default is None
        and c.server_default is None
        and c.autoincrement is not True
    )
    return {**{c.name: _filler(c, n) for c in required}, **key}


_KEYS: list[tuple[str, dict[str, object]]] = [
    ("secrets", {"name": "gh"}),
    ("work_sources", {"slug": "acme"}),
    ("work_sources", {"provider": "github", "forge_id": "frg_github", "locator": "acme/demo"}),
    ("repositories", {"slug": "demo"}),
    ("repositories", {"forge_id": "frg_github", "owner": "acme", "repo": "demo"}),
    ("keyed_locks", {"namespace": "graph_name", "key": "release"}),
    ("routines", {"name": "nightly"}),
    ("work_items", {"source": "hub", "ref": "1"}),
    ("work_item_sequence", {"source": "hub"}),
    ("garden_proposal_closures", {"source": "hub", "ref": "1"}),
    ("questions", {"question_id": "qn_shared"}),
    ("question_answers", {"question_id": "qn_shared"}),
    ("transcript_segments", {"segment_id": "seg_shared", "turn_range_start": 0}),
    (
        "transcript_events",
        {"segment_id": "seg_shared", "extractor_version": "v1", "kind": "tool", "turn_path": "0", "occurrence": 0},
    ),
    ("transcript_event_derivations", {"segment_id": "seg_shared", "extractor_version": "v1"}),
]


def _insert(tenants: _Tenants, tenant: TenantId, table: sa.Table, row: Mapping[str, object]) -> None:
    store = scoped_connections(tenants.engine, tenant)
    if is_project_keyed(table) and "project_id" not in row:
        row = {**row, "project_id": default_project(tenants.engine, tenant)}
    with store.write("insert", expect=(IntegrityError,)) as conn:
        conn.execute(store.insert(table).values(**row))


@pytest.mark.parametrize(("table_name", "key"), _KEYS, ids=[f"{name}-{'-'.join(key)}" for name, key in _KEYS])
def test_a_rescoped_key_holds_one_value_in_each_tenant_and_refuses_a_duplicate_within_one(
    tenants: _Tenants, table_name: str, key: dict[str, object]
) -> None:
    table = schema.metadata.tables[table_name]
    _insert(tenants, tenants.first, table, _row(table, key, 1))
    _insert(tenants, tenants.second, table, _row(table, key, 2))

    with pytest.raises(IntegrityError):
        _insert(tenants, tenants.first, table, _row(table, key, 3))
    holding = sa.select(table.c.tenant_id).where(*(table.c[name] == value for name, value in key.items()))
    with tenants.engine.connect() as conn:
        holders = sorted(conn.execute(hub_scoped(holding)).scalars())
    assert holders == sorted([tenants.first, tenants.second])


def _authoring(tenants: _Tenants, tenant: TenantId) -> ConfigAuthoring:
    store = scoped_connections(tenants.engine, tenant)
    return ConfigAuthoring(
        work_sources=WorkSourceRecordStore(store),
        repositories=RepositoryRecordStore(store),
        forges=ForgeRecordStore(store),
        credentials=CredentialRecordStore(store),
        offers=ForgeKindOffers(),
        secrets=SecretStore(store),
        cipher=secret_cipher(hub_key_provider({}, data_dir=tenants.tmp_path / "data")),
        apply_writer=ConfigApplyStore(store),
        import_writer=ConfigImportStore(store),
        transactions=HubTransactions(store),
        secret_references=SecretReferrersStore(store),
        forge_references=ForgeReferrersStore(store),
        credential_references=CredentialReferrersStore(store),
        clock=FixedClock(_AT),
    )


def test_two_tenants_each_configure_a_same_named_secret_credential_source_and_repository_on_one_forge_repository(
    tenants: _Tenants,
) -> None:
    on_github: dict[TenantId, ForgeChoice] = {}
    acting: dict[TenantId, CredentialChoice] = {}
    for tenant in (tenants.first, tenants.second):
        authoring = _authoring(tenants, tenant)
        authoring.create_secret(SecretName.parse("gh"), f"token-of-{tenant}", _CLI)
        forge = authoring.create_forge("github", "GitHub", "github", ForgeFields(GITHUB_API_BASE, None), _CLI)
        on_github[tenant] = ForgeChoice(forge=forge.forge_id, named=forge)
        credential = authoring.create_credential(token_credential_draft(forge.forge_id, "gh", slug="gh"), _CLI)
        acting[tenant] = CredentialChoice(credential=credential.slug, named=credential)
        authoring.create_work_source_naming("acme", None, _SOURCE, on_github[tenant], _CLI, credential=acting[tenant])
        authoring.create_repository_naming("demo", None, _REPO, on_github[tenant], _CLI, credential=acting[tenant])

    first = _authoring(tenants, tenants.first)
    github, credential = on_github[tenants.first], acting[tenants.first]
    with pytest.raises(SecretAlreadyExists):
        first.create_secret(SecretName.parse("gh"), "again", _CLI)
    assert github.named is not None
    with pytest.raises(CredentialSlugTaken):
        first.create_credential(token_credential_draft(github.named.forge_id, "gh", slug="gh"), _CLI)
    with pytest.raises(WorkSourceSlugTaken):
        first.create_work_source_naming("acme", None, _SOURCE, github, _CLI, credential=credential)
    with pytest.raises(WorkSourceLocatorTaken):
        first.create_work_source_naming("acme-again", None, _SOURCE, github, _CLI, credential=credential)
    with pytest.raises(RepositorySlugTaken):
        first.create_repository_naming("demo", None, _REPO, github, _CLI, credential=credential)
    with pytest.raises(RepositoryCoordinateTaken):
        first.create_repository_naming("demo-again", None, _REPO, github, _CLI, credential=credential)


def test_each_tenants_hub_source_numbers_its_work_items_from_one(tenants: _Tenants) -> None:
    first = WorkItemStore(scoped_connections(tenants.engine, tenants.first))
    second = WorkItemStore(scoped_connections(tenants.engine, tenants.second))

    assert [first.allocate_ref("hub"), first.allocate_ref("hub")] == ["1", "2"]
    assert [second.allocate_ref("hub"), second.allocate_ref("hub"), first.allocate_ref("hub")] == ["1", "2", "3"]


def _lock_rows(tenants: _Tenants, namespace: LockNamespace) -> list[tuple[str, str]]:
    locks = schema.keyed_locks
    with tenants.engine.connect() as conn:
        rows = conn.execute(
            hub_scoped(sa.select(locks.c.tenant_id, locks.c.key).where(locks.c.namespace == namespace))
        ).all()
    return sorted((row.tenant_id, row.key) for row in rows)


def test_two_tenants_locking_one_graph_name_each_hold_their_own_lock_row(tenants: _Tenants) -> None:
    for tenant in (tenants.first, tenants.second):
        with HubTransactions(scoped_connections(tenants.engine, tenant)).begin() as unit:
            unit.lock_set(keys=[graph_name_lock("release")])

    assert _lock_rows(tenants, LockNamespace.GRAPH_NAME) == sorted(
        [(tenants.first, "release"), (tenants.second, "release")]
    )


def test_two_tenants_locking_one_work_ref_each_hold_their_own_lock_row(tenants: _Tenants) -> None:
    pointer = WorkRef(source="hub", ref="7")
    for tenant in (tenants.first, tenants.second):
        store = scoped_connections(tenants.engine, tenant)
        with locked_unit(store, [], keys=[work_ref_lock(pointer)]):
            pass

    held = [tenant for tenant, _ in _lock_rows(tenants, LockNamespace.WORK_REF)]
    assert held == sorted([tenants.first, tenants.second])


def _ask(tenants: _Tenants, tenant: TenantId, question: str) -> ChunkQuestionsStore:
    store = scoped_connections(tenants.engine, tenant)
    _insert(
        tenants,
        tenant,
        schema.questions,
        {
            "question_id": "qn_shared",
            "chunk_id": f"ch_{tenant}",
            "runner_id": "rn_asker",
            "epoch": 1,
            "question": question,
            "options": "[]",
            "asked_at": _AT,
        },
    )
    return ChunkQuestionsStore(store, FixedClock(_AT))


def _answer(tenants: _Tenants, tenant: TenantId, questions: ChunkQuestionsStore, answer: str, by: str) -> AnswerOutcome:
    with chunk_unit(scoped_connections(tenants.engine, tenant), f"ch_{tenant}") as unit:
        return questions.answer_question("qn_shared", answer=answer, answered_by=by, at=_AT, transaction=unit)


def test_a_question_id_reused_in_another_tenant_is_a_different_question(tenants: _Tenants) -> None:
    first = _ask(tenants, tenants.first, "ship it?")
    second = _ask(tenants, tenants.second, "roll back?")

    assert _answer(tenants, tenants.first, first, "yes", "alice").won
    first.record_answer_delivered(question_id="qn_shared", chunk_id=f"ch_{tenants.first}", at=_AT)
    unanswered = second.get_question("qn_shared")
    assert unanswered is not None
    assert (unanswered.question, unanswered.answered, unanswered.delivered) == ("roll back?", False, False)

    assert _answer(tenants, tenants.second, second, "no", "bob").won
    lost = _answer(tenants, tenants.first, first, "maybe", "carol")
    assert (lost.won, lost.answer) == (False, "yes")
    answered = second.get_question("qn_shared")
    assert answered is not None
    assert (answered.answer, answered.delivered) == ("no", False)
