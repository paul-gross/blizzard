"""``ConfigAuthoring`` over the real stores — one change row per committed write,
committed with the record (component tier, migrated sqlite-on-disk)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, Unpack

import pytest
from sqlalchemy import Engine, func

from tests.support.scaffolding import OP, config_authoring, hub_store_connections, keyed_unit, migrated_hub_at
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.apply import (
    ApplyEntryRefused,
    ConfigDeclaration,
    RepositoryDeclaration,
    StoredConfig,
    WorkSourceDeclaration,
)
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.changes import (
    ChangeContext,
    ChangeOp,
    ConfigChange,
    Door,
    FieldChange,
    RecordKind,
    RecordRef,
    RecordState,
)
from winter_fleet.hub.domain.config.credential_naming import CredentialId, CredentialUnavailable
from winter_fleet.hub.domain.config.credential_resolution import TOKEN_BINDING, token_credential_draft
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential, binding_named
from winter_fleet.hub.domain.config.errors import ConfigRevisionConflict
from winter_fleet.hub.domain.config.forges import GITHUB_API_BASE, ConfiguredForge, ForgeFields, ForgeId
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    RepositoryCoordinateTaken,
    RepositoryEdit,
    RepositoryFields,
    RepositoryId,
    RepositorySlugTaken,
)
from winter_fleet.hub.domain.config.secrets import SecretName, SecretReferenced
from winter_fleet.hub.domain.config.work_sources import (
    ConfiguredWorkSource,
    WorkSourceEdit,
    WorkSourceFields,
    WorkSourceId,
    WorkSourceLocatorTaken,
    WorkSourceSlugTaken,
)
from winter_fleet.hub.secrets import hub_key_provider
from winter_fleet.hub.store.internal.config_change_store import ConfigChangeStore
from winter_fleet.hub.store.internal.credential_record_store import CredentialRecordStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.secret_referrers import SecretReferrersStore
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from winter_fleet.hub.store.schema import config_changes

_NOW = datetime(2026, 10, 4, 12, 0, 0, tzinfo=UTC)
#: The forge every record below names, stored by the world before any of them.
_FORGE_ID = ForgeId("frg_01KX9FORGEAUTHORING00000000")
#: The credential every record below acts with, reading the secret ``gh``, stored by the world before any of them.
_CREDENTIAL_ID = CredentialId("cred_gh")
_FIELDS = WorkSourceFields(
    provider="github", locator="acme/demo", forge_id=_FORGE_ID, annotate=False, credential_id=_CREDENTIAL_ID
)
_REPO = RepositoryFields(
    forge_id=_FORGE_ID, owner="acme", repo="demo", base_branch="master", credential_id=_CREDENTIAL_ID
)
_CLI = ChangeContext(actor="alice", door=Door.CLI)


#: The kinds whose change rows the world writes before any test acts.
_SETUP_KINDS = (
    RecordKind.PROJECT,
    RecordKind.FORGE,
    RecordKind.URGENCY,
    RecordKind.TENANT_SETTINGS,
    RecordKind.CREDENTIAL,
)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine: Engine = create_engine_from_url(db_url)
        connections = hub_store_connections(self.engine)
        self.secrets = SecretStore(connections)
        self.sources = WorkSourceRecordStore(connections)
        self.repos = RepositoryRecordStore(connections)
        self.forges = ForgeRecordStore(connections)
        self.referrers = SecretReferrersStore(connections)
        self.log = ConfigChangeStore(connections)
        keys = hub_key_provider({}, data_dir=tmp_path / "data")
        self.authoring: ConfigAuthoring = config_authoring(self.engine, keys=keys, clock=FixedClock(_NOW))
        forge, change = ConfiguredForge.new(
            "github", "GitHub", "github", ForgeFields(GITHUB_API_BASE, None), OP, at=_NOW, forge_id=_FORGE_ID
        )
        ForgeRecordStore(connections).create(forge, change=change)
        self.authoring.create_secret(SecretName.parse("gh"), "tok-planted", OP)
        self.credentials = CredentialRecordStore(connections)
        credential, created = ConfiguredCredential.new(
            token_credential_draft(_FORGE_ID, "gh", slug="gh"),
            binding_named(TOKEN_BINDING),
            OP,
            at=_NOW,
            credential_id=_CREDENTIAL_ID,
        )
        with keyed_unit(self.engine, sorted(credential.locks())) as unit:
            self.credentials.create(credential, change=created, transaction=unit)

    def credential(self) -> ConfiguredCredential:
        record = self.credentials.get(_CREDENTIAL_ID)
        assert record is not None
        return record

    def changes(self) -> list[ConfigChange]:
        """The change log past the store's default project, whose ``create`` row the migration wrote, and the forge
        the world stores first."""
        page = self.log.page(before=None, limit=100, record_kind=None, record_key=None)
        return [change for change in reversed(page) if change.record_kind not in _SETUP_KINDS]

    def count(self) -> int:
        """How many change rows the log holds past the store's default project's and the world's forge's."""
        with self.engine.connect() as conn:
            return conn.execute(
                hub_store_connections(self.engine)
                .select(config_changes, func.count())
                .where(config_changes.c.record_kind.not_in([kind.value for kind in _SETUP_KINDS]))
            ).scalar_one()

    def source(self, name: str = "demo") -> ConfiguredWorkSource:
        record = self.sources.resolve(name)
        assert record is not None
        return record

    def repo(self, name: str = "demo") -> ConfiguredRepository:
        record = self.repos.resolve(name)
        assert record is not None
        return record


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def test_a_secret_create_appends_one_row_with_no_value(world: _World) -> None:
    (row,) = world.changes()
    assert (row.record_kind, row.record_key, row.revision, row.op, row.actor, row.door) == (
        RecordKind.SECRET,
        "gh",
        1,
        ChangeOp.CREATE,
        "op",
        Door.API,
    )
    assert row.diff == ()
    assert "tok-planted" not in repr(row)


def test_each_secret_verb_appends_exactly_one_row(world: _World) -> None:
    world.authoring.retire_credential(world.credential(), OP)
    record = world.secrets.get("gh")
    assert record is not None
    replaced = world.authoring.replace_secret(record, "v2", _CLI)
    world.authoring.retire_secret(replaced, _CLI)
    retired = world.secrets.get("gh")
    assert retired is not None
    world.authoring.enable_secret(retired, _CLI)

    ops = [(c.op, c.revision, c.door) for c in world.changes()[1:]]
    assert ops == [
        (ChangeOp.REPLACE, 2, Door.CLI),
        (ChangeOp.RETIRE, 2, Door.CLI),
        (ChangeOp.ENABLE, 2, Door.CLI),
    ]
    assert world.changes()[2].diff == (FieldChange("retired", False, True),)


def test_a_secret_retire_or_enable_that_changes_nothing_appends_nothing(world: _World) -> None:
    world.authoring.retire_credential(world.credential(), OP)
    record = world.secrets.get("gh")
    assert record is not None
    assert world.authoring.enable_secret(record, OP) is False
    assert world.authoring.retire_secret(record, OP) is True
    retired = world.secrets.get("gh")
    assert retired is not None
    assert world.authoring.retire_secret(retired, OP) is False
    assert world.count() == 2


def test_a_work_source_create_records_the_diff_and_revision_one(world: _World) -> None:
    created = world.authoring.create_work_source("demo", None, _FIELDS, _CLI)

    assert (created.revision, created.created_by, created.retired) == (1, "alice", False)
    row = world.changes()[-1]
    assert (row.record_kind, row.record_key, row.op, row.revision, row.door) == (
        RecordKind.WORK_SOURCE,
        created.work_source_id,
        ChangeOp.CREATE,
        1,
        Door.CLI,
    )
    assert {d.field: (d.old, d.new) for d in row.diff} == {
        "slug": (None, "demo"),
        "name": (None, "demo"),
        "provider": (None, "github"),
        "locator": (None, "acme/demo"),
        "forge": (None, _FORGE_ID),
        "annotate": (None, False),
        "credential": (None, _CREDENTIAL_ID),
    }


def test_edit_retire_and_enable_each_move_the_revision_and_append_one_row(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    edited = world.authoring.edit_work_source(record, WorkSourceEdit(annotate=True), _CLI)
    retired = world.authoring.retire_work_source(edited, _CLI)
    enabled = world.authoring.enable_work_source(retired, _CLI)

    assert [r.revision for r in (edited, retired, enabled)] == [2, 3, 4]
    assert world.source() == enabled
    tail = [(c.op, c.revision) for c in world.changes()[-3:]]
    assert tail == [(ChangeOp.EDIT, 2), (ChangeOp.RETIRE, 3), (ChangeOp.ENABLE, 4)]
    assert world.changes()[-3].diff == (FieldChange("annotate", False, True),)
    assert world.changes()[-2].diff == (FieldChange("retired", False, True),)
    assert world.sources.list_all(include_retired=False) == [enabled]


def test_a_write_that_changes_nothing_writes_nothing(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    before = world.count()

    assert world.authoring.edit_work_source(record, WorkSourceEdit(), OP) == record
    assert (
        world.authoring.edit_work_source(record, WorkSourceEdit(annotate=False, credential_id=_CREDENTIAL_ID), OP)
        == record
    )
    assert world.authoring.enable_work_source(record, OP) == record
    retired = world.authoring.retire_work_source(record, OP)
    assert world.authoring.retire_work_source(retired, OP) == retired

    assert world.count() == before + 1
    assert world.source().revision == 2


def test_a_stale_revision_conflicts_and_writes_nothing(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    world.authoring.edit_work_source(record, WorkSourceEdit(annotate=True), OP)
    before = world.count()

    with pytest.raises(ConfigRevisionConflict) as caught:
        world.authoring.edit_work_source(record, WorkSourceEdit(annotate=False, locator="acme/x"), OP)
    assert caught.value.current == 2
    with pytest.raises(ConfigRevisionConflict):
        world.authoring.retire_work_source(record, OP, if_match=1)
    assert world.count() == before


def test_a_taken_name_or_locator_is_refused_and_names_the_holder(world: _World) -> None:
    world.authoring.create_work_source("demo", None, _FIELDS, OP)
    before = world.count()

    with pytest.raises(WorkSourceSlugTaken):
        world.authoring.create_work_source("demo", None, _FIELDS, OP)
    with pytest.raises(WorkSourceLocatorTaken) as caught:
        world.authoring.create_work_source("demo2", None, _FIELDS, OP)
    assert caught.value.holder == "demo"
    assert world.count() == before


def test_one_locator_is_held_once_on_each_forge(world: _World) -> None:
    ghe = world.authoring.create_forge("ghe", "GHE", "github", ForgeFields("https://ghe.acme.example/api/v3", None), OP)
    world.authoring.create_work_source("demo", None, _FIELDS, OP)
    on_ghe = world.authoring.create_credential(token_credential_draft(ghe.forge_id, "gh", slug="ghe-gh"), OP)

    twin = world.authoring.create_work_source(
        "demo2", None, replace(_FIELDS, forge_id=ghe.forge_id, credential_id=on_ghe.credential_id), OP
    )

    assert (twin.fields.locator, twin.fields.forge_id) == (_FIELDS.locator, ghe.forge_id)


def test_a_retired_source_keeps_its_locator_claim(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    world.authoring.retire_work_source(record, OP)

    with pytest.raises(WorkSourceLocatorTaken) as caught:
        world.authoring.create_work_source("demo2", None, _FIELDS, OP)
    assert caught.value.holder == "demo"


def test_a_missing_or_retired_credential_is_refused_and_nothing_is_written(world: _World) -> None:
    before = world.count()
    with pytest.raises(CredentialUnavailable, match="unknown"):
        world.authoring.create_work_source("demo", None, replace(_FIELDS, credential_id=CredentialId("cred_nope")), OP)
    world.authoring.retire_credential(world.credential(), OP)
    with pytest.raises(CredentialUnavailable, match="retired"):
        world.authoring.create_work_source("demo", None, _FIELDS, OP)
    assert world.count() == before
    assert world.sources.resolve("demo") is None


def test_enabling_a_source_whose_credential_was_retired_is_refused(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    retired = world.authoring.retire_work_source(record, OP)
    world.authoring.retire_credential(world.credential(), OP)
    before = world.count()

    with pytest.raises(CredentialUnavailable):
        world.authoring.enable_work_source(retired, OP)
    assert world.count() == before
    assert world.source().retired is True


def test_retiring_a_referenced_secret_is_refused_and_nothing_is_written(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    secret = world.secrets.get("gh")
    assert secret is not None
    before = world.count()

    with pytest.raises(SecretReferenced) as caught:
        world.authoring.retire_secret(secret, OP)
    assert caught.value.referrers == [
        RecordRef(RecordKind.CREDENTIAL, _CREDENTIAL_ID, "gh"),
        RecordRef(RecordKind.WORK_SOURCE, record.work_source_id, "demo"),
    ]
    assert "work_source demo" in str(caught.value)
    assert not world.secrets.is_retired("gh")
    assert world.count() == before


def test_a_retired_referrer_no_longer_blocks_the_secret(world: _World) -> None:
    record = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    secret = world.secrets.get("gh")
    assert secret is not None
    assert world.referrers.referrers_of(["gh", "other"]) == {
        "gh": [
            RecordRef(RecordKind.CREDENTIAL, _CREDENTIAL_ID, "gh"),
            RecordRef(RecordKind.WORK_SOURCE, record.work_source_id, "demo"),
        ],
        "other": [],
    }

    world.authoring.retire_work_source(record, OP)
    world.authoring.retire_credential(world.credential(), OP)

    assert world.referrers.referrers_of(["gh"]) == {"gh": []}
    assert world.authoring.retire_secret(secret, OP) is True


def test_the_log_pages_newest_first_and_filters_by_record(world: _World) -> None:
    world.authoring.create_work_source("demo", None, _FIELDS, OP)
    world.authoring.edit_work_source(world.source(), WorkSourceEdit(annotate=True), OP)

    everything = world.log.page(before=None, limit=100, record_kind=None, record_key=None)
    ids = [c.id for c in everything if c.id is not None]
    assert ids == sorted(ids, reverse=True)
    assert (
        len(everything) == 3 + 5
    )  # and the migration's project, urgency, and settings rows, the forge's and credential's
    older = world.log.page(before=ids[0], limit=1, record_kind=None, record_key=None)
    assert [c.id for c in older] == [ids[1]]
    only = world.log.page(
        before=None, limit=100, record_kind=RecordKind.WORK_SOURCE, record_key=world.source().work_source_id
    )
    assert [c.op for c in only] == [ChangeOp.EDIT, ChangeOp.CREATE]


# --- Repositories ------------------------------------------------------------------


def test_a_repository_create_records_the_diff_and_revision_one(world: _World) -> None:
    created = world.authoring.create_repository("demo", None, _REPO, _CLI)

    assert (created.revision, created.created_by, created.retired) == (1, "alice", False)
    assert world.repo() == created
    row = world.changes()[-1]
    assert (row.record_kind, row.record_key, row.op, row.revision, row.door) == (
        RecordKind.REPOSITORY,
        created.repository_id,
        ChangeOp.CREATE,
        1,
        Door.CLI,
    )
    assert {d.field: (d.old, d.new) for d in row.diff} == {
        "slug": (None, "demo"),
        "name": (None, "demo"),
        "forge": (None, _FORGE_ID),
        "owner": (None, "acme"),
        "repo": (None, "demo"),
        "base_branch": (None, "master"),
        "landing_policy": (None, "merge-on-checks"),
        "history": (None, "any"),
        "allow_no_ci": (None, False),
        "credential": (None, _CREDENTIAL_ID),
    }


def test_repository_edit_retire_and_enable_each_move_the_revision_and_append_one_row(world: _World) -> None:
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    edited = world.authoring.edit_repository(record, RepositoryEdit(base_branch="main"), _CLI, if_match=1)
    retired = world.authoring.retire_repository(edited, _CLI)
    enabled = world.authoring.enable_repository(retired, _CLI)

    assert [r.revision for r in (edited, retired, enabled)] == [2, 3, 4]
    assert world.repo() == enabled
    tail = [(c.op, c.revision, c.record_kind) for c in world.changes()[-3:]]
    assert tail == [
        (ChangeOp.EDIT, 2, RecordKind.REPOSITORY),
        (ChangeOp.RETIRE, 3, RecordKind.REPOSITORY),
        (ChangeOp.ENABLE, 4, RecordKind.REPOSITORY),
    ]
    assert world.changes()[-3].diff == (FieldChange("base_branch", "master", "main"),)
    assert world.repos.list_all(include_retired=False) == [enabled]


def test_a_retired_repository_reads_the_time_of_its_newest_retirement_and_an_enabled_one_none(world: _World) -> None:
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    assert world.repo().retired_at is None

    retired = world.authoring.retire_repository(record, OP)
    assert (world.repo().retired, world.repo().retired_at) == (True, _NOW)
    assert world.repos.list_all(include_retired=True)[0].retired_at == _NOW

    world.authoring.enable_repository(retired, OP)
    assert (world.repo().retired, world.repo().retired_at) == (False, None)


def test_a_repository_write_that_changes_nothing_writes_nothing(world: _World) -> None:
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    before = world.count()

    assert world.authoring.edit_repository(record, RepositoryEdit(owner="acme"), OP) == record
    assert world.authoring.enable_repository(record, OP) == record
    assert world.count() == before


def test_a_stale_repository_revision_conflicts_and_writes_nothing(world: _World) -> None:
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    world.authoring.edit_repository(record, RepositoryEdit(base_branch="main"), OP)
    before = world.count()

    with pytest.raises(ConfigRevisionConflict) as caught:
        world.authoring.edit_repository(record, RepositoryEdit(base_branch="dev"), OP)
    assert caught.value.current == 2
    assert f"repository {record.repository_id}" in str(caught.value)
    with pytest.raises(ConfigRevisionConflict):
        world.authoring.retire_repository(world.repo(), OP, if_match=1)
    assert world.count() == before


def test_a_taken_repository_name_or_coordinate_is_refused_naming_the_holder(world: _World) -> None:
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    world.authoring.retire_repository(record, OP)
    before = world.count()

    with pytest.raises(RepositorySlugTaken):
        world.authoring.create_repository("demo", None, _REPO, OP)
    with pytest.raises(RepositoryCoordinateTaken) as caught:
        world.authoring.create_repository("demo2", None, _REPO, OP)
    assert caught.value.holder == "demo"
    other = world.authoring.create_repository("other", None, replace(_REPO, repo="other"), OP)
    with pytest.raises(RepositoryCoordinateTaken):
        world.authoring.edit_repository(other, RepositoryEdit(repo="demo"), OP)
    assert world.count() == before + 1


def test_a_repository_with_a_missing_or_retired_credential_is_refused(world: _World) -> None:
    before = world.count()
    with pytest.raises(CredentialUnavailable, match="unknown") as caught:
        world.authoring.create_repository("demo", None, replace(_REPO, credential_id=CredentialId("cred_nope")), OP)
    assert caught.value.field == "credential"
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    retired = world.authoring.retire_repository(record, OP)
    world.authoring.retire_credential(world.credential(), OP)
    after = world.count()

    with pytest.raises(CredentialUnavailable, match="retired"):
        world.authoring.enable_repository(retired, OP)
    assert world.count() == after == before + 2
    assert world.repo().retired is True


def test_an_active_repository_blocks_retiring_its_secret_until_it_is_retired(world: _World) -> None:
    source = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    world.authoring.retire_work_source(source, OP)
    record = world.authoring.create_repository("demo", None, _REPO, OP)
    secret = world.secrets.get("gh")
    assert secret is not None

    refs = [
        RecordRef(RecordKind.CREDENTIAL, _CREDENTIAL_ID, "gh"),
        RecordRef(RecordKind.REPOSITORY, record.repository_id, "demo"),
    ]
    assert world.referrers.referrers_of(["gh"]) == {"gh": refs}
    with pytest.raises(SecretReferenced) as caught:
        world.authoring.retire_secret(secret, OP)
    assert caught.value.referrers == refs

    world.authoring.retire_repository(record, OP)
    world.authoring.retire_credential(world.credential(), OP)
    assert world.referrers.referrers_of(["gh"]) == {"gh": []}
    assert world.authoring.retire_secret(secret, OP) is True


def test_referrers_union_every_kind_ordered_by_kind_then_key(world: _World) -> None:
    source = world.authoring.create_work_source("demo", None, _FIELDS, OP)
    repository = world.authoring.create_repository("demo", None, _REPO, OP)

    assert world.referrers.referrers_of(["gh"]) == {
        "gh": [
            RecordRef(RecordKind.CREDENTIAL, _CREDENTIAL_ID, "gh"),
            RecordRef(RecordKind.REPOSITORY, repository.repository_id, "demo"),
            RecordRef(RecordKind.WORK_SOURCE, source.work_source_id, "demo"),
        ]
    }


# --- Declarative apply -----------------------------------------------------------------

_APPLY = ChangeContext(actor="alice", door=Door.APPLY, apply_id="apl_ONE")


class _StatedSourceFields(TypedDict, total=False):
    annotate: bool


def _source_declaration(name: str, locator: str, **stated: Unpack[_StatedSourceFields]) -> WorkSourceDeclaration:
    return WorkSourceDeclaration(
        slug=name,
        name=None,
        fields=replace(_FIELDS, locator=locator),
        edit=WorkSourceEdit(**stated),
        work_source_id=WorkSourceId(f"wsrc_{name}"),
    )


def _repo_declaration(slug: str) -> RepositoryDeclaration:
    return RepositoryDeclaration(
        slug=slug,
        name=None,
        fields=_REPO,
        edit=RepositoryEdit(),
        repository_id=RepositoryId(f"repo_{slug}"),
    )


def _apply(world: _World, declaration: ConfigDeclaration, ctx: ChangeContext = _APPLY, *, dry_run: bool = False):
    stored = StoredConfig(
        work_sources={
            s.slug: s
            for s in world.sources.list_all(include_retired=True)
            if s.slug in {d.slug for d in declaration.work_sources}
        },
        repositories={
            r.slug: r
            for r in world.repos.list_all(include_retired=True)
            if r.slug in {d.slug for d in declaration.repositories}
        },
        secrets=dict.fromkeys(declaration.secrets, RecordState.ACTIVE),
    )
    return world.authoring.apply(declaration, stored, ctx, judge=lambda plan: None, dry_run=dry_run).outcomes


_DECLARATION = ConfigDeclaration(
    secrets=("gh",),
    work_sources=(_source_declaration("demo", "acme/demo"),),
    repositories=(_repo_declaration("demo"),),
)


def test_an_apply_commits_every_write_with_the_door_and_one_shared_apply_id(world: _World) -> None:
    before = world.count()
    outcomes = _apply(world, _DECLARATION)
    assert [(o.kind, o.key, o.op) for o in outcomes] == [
        (RecordKind.WORK_SOURCE, "demo", ChangeOp.CREATE),
        (RecordKind.REPOSITORY, "demo", ChangeOp.CREATE),
    ]
    rows = world.changes()[before:]
    assert [(r.door, r.apply_id, r.actor) for r in rows] == [(Door.APPLY, "apl_ONE", "alice")] * 2
    assert world.source().revision == 1 and world.repo().revision == 1


def test_a_second_apply_of_the_same_declaration_appends_nothing(world: _World) -> None:
    _apply(world, _DECLARATION)
    written = world.count()
    declaration = replace(
        _DECLARATION,
        work_sources=(
            replace(_source_declaration("demo", "acme/demo"), edit=WorkSourceEdit(locator="acme/demo", annotate=False)),
        ),
    )
    outcomes = _apply(world, declaration)
    assert [o.op for o in outcomes] == [None, None]
    assert world.count() == written


def test_a_dry_run_writes_nothing_and_returns_the_outcomes_of_the_real_apply(world: _World) -> None:
    before = world.count()
    dry = _apply(world, _DECLARATION, replace(_APPLY, apply_id=None), dry_run=True)
    assert world.count() == before
    assert world.sources.resolve("demo") is None and world.repos.resolve("demo") is None
    assert _apply(world, _DECLARATION) == dry


def test_a_dry_run_reaches_the_refusals_a_real_apply_reaches(world: _World) -> None:
    world.authoring.retire_credential(world.credential(), OP)
    before = world.count()
    for dry_run in (True, False):
        with pytest.raises(ApplyEntryRefused) as caught:
            _apply(world, _DECLARATION, dry_run=dry_run)
        assert isinstance(caught.value.cause, CredentialUnavailable)
    assert world.count() == before


def test_a_refusal_on_a_later_entry_leaves_the_earlier_creates_unwritten(world: _World) -> None:
    before = world.count()
    declaration = ConfigDeclaration(
        work_sources=(
            _source_declaration("first", "acme/first"),
            _source_declaration("second", "acme/second"),
            _source_declaration("third", "acme/first"),
        )
    )
    with pytest.raises(ApplyEntryRefused) as caught:
        _apply(world, declaration)
    assert (caught.value.section, caught.value.index) == ("work_sources", 2)
    assert isinstance(caught.value.cause, WorkSourceLocatorTaken)
    assert world.count() == before
    assert world.sources.resolve("first") is None and world.sources.resolve("second") is None


def test_an_edit_and_an_enable_commit_in_one_transaction_at_consecutive_revisions(world: _World) -> None:
    _apply(world, _DECLARATION)
    world.authoring.retire_work_source(world.source(), OP)
    outcomes = _apply(
        world, replace(_DECLARATION, work_sources=(_source_declaration("demo", "acme/demo", annotate=True),))
    )
    assert [o.op for o in outcomes] == [ChangeOp.ENABLE, ChangeOp.EDIT, None]
    record = world.source()
    assert (record.revision, record.retired, record.fields.annotate) == (4, False, True)


def test_a_lost_race_on_a_row_refuses_the_whole_apply(world: _World) -> None:
    _apply(world, _DECLARATION)
    stale = world.source()
    world.authoring.edit_work_source(stale, WorkSourceEdit(annotate=True), OP)
    declaration = ConfigDeclaration(work_sources=(_source_declaration("demo", "acme/demo", annotate=True),))
    stored = StoredConfig(work_sources={"demo": stale}, repositories={}, secrets={})
    before = world.count()
    with pytest.raises(ApplyEntryRefused) as caught:
        world.authoring.apply(declaration, stored, _APPLY, judge=lambda plan: None, dry_run=False)
    assert isinstance(caught.value.cause, ConfigRevisionConflict)
    assert world.count() == before
