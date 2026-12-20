"""Forges over the real stores: the forge verbs and their refusals, a record write naming its forge — and refused an
address field the forge carries — and a forge edit moving every record that names it (component tier, migrated
sqlite-on-disk)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.scaffolding import (
    OP,
    config_authoring,
    hub_store_connections,
    migrated_hub_at,
    seed_token_credential,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, Door, FieldChange, RecordKind, RecordRef
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credential_resolution import CredentialChoice
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential
from winter_fleet.hub.domain.config.forge_resolution import FieldMovedToForge, ForgeChoice, ForgeRequired, MovedField
from winter_fleet.hub.domain.config.forges import (
    GITHUB_API_BASE,
    ConfiguredForge,
    ForgeEdit,
    ForgeFields,
    ForgeInUse,
    ForgeOriginTaken,
    ForgeRetired,
    ForgeUnavailable,
)
from winter_fleet.hub.domain.config.repositories import RepositoryDraft, RepositoryEdit
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.domain.config.work_sources import (
    WorkSourceDraft,
    WorkSourceEdit,
)
from winter_fleet.hub.secrets import hub_key_provider
from winter_fleet.hub.store.internal.config_change_store import ConfigChangeStore
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.repository_record_store import RepositoryRecordStore
from winter_fleet.hub.store.internal.work_source_record_store import WorkSourceRecordStore

_NOW = datetime(2026, 10, 25, 12, 0, 0, tzinfo=UTC)
_CLI = ChangeContext(actor="alice", door=Door.CLI)
_GHE = "https://ghe.acme.internal/api/v3"
_REPO = RepositoryDraft(owner="acme", repo="demo", base_branch="main")
_SOURCE = WorkSourceDraft(provider="github", locator="acme/demo", annotate=False)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine: Engine = create_engine_from_url(db_url)
        connections = hub_store_connections(self.engine)
        self.forges = ForgeRecordStore(connections)
        self.repos = RepositoryRecordStore(connections)
        self.sources = WorkSourceRecordStore(connections)
        self.log = ConfigChangeStore(connections)
        self.keys = hub_key_provider({}, data_dir=tmp_path / "data")
        self.authoring: ConfigAuthoring = config_authoring(self.engine, keys=self.keys, clock=FixedClock(_NOW))
        self.authoring.create_secret(SecretName.parse("gh"), "tok", OP)

    def retire_credentials(self, forge: ConfiguredForge) -> ConfiguredCredential:
        """Retire the ``gh`` credential on ``forge``, so the forge may retire too; the retired credential."""
        held = seed_token_credential(self.engine, self.authoring, forge.forge_id, "gh")
        return self.authoring.retire_credential(held, _CLI)

    def credential_id(self, forge: ConfiguredForge) -> CredentialId:
        return seed_token_credential(self.engine, self.authoring, forge.forge_id, "gh").credential_id

    def credential(self, forge: ConfiguredForge) -> CredentialChoice:
        named = seed_token_credential(self.engine, self.authoring, forge.forge_id, "gh")
        return CredentialChoice(credential=named.slug, named=named)

    def ghe(self) -> ConfiguredForge:
        return self.authoring.create_forge("ghe", "Acme GHE", "github", ForgeFields(_GHE, None), _CLI)


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def test_a_forge_is_stored_canonical_and_its_create_logged_by_id(world: _World) -> None:
    forge = world.authoring.create_forge(
        "ghe", None, "github", ForgeFields("HTTPS://GHE.Acme.Internal:443/api/v3/", " "), _CLI
    )
    assert forge.fields == ForgeFields(_GHE, None)
    assert world.forges.resolve("ghe") == forge
    (row,) = world.log.page(before=None, limit=10, record_kind=RecordKind.FORGE, record_key=None)
    assert (row.record_key, row.op, row.diff) == (
        forge.forge_id,
        ChangeOp.CREATE,
        (
            FieldChange("slug", None, "ghe"),
            FieldChange("name", None, "ghe"),
            FieldChange("kind", None, "github"),
            FieldChange("api_base", None, _GHE),
        ),
    )


@pytest.mark.parametrize("delays", [None, (), (2.0, 0.0, 5.5)], ids=["unset", "no-retry", "waits"])
def test_the_store_keeps_unset_empty_and_listed_retry_waits_apart(
    world: _World, delays: tuple[float, ...] | None
) -> None:
    created = world.authoring.create_forge(
        "ghe", None, "github", ForgeFields(_GHE, None, attempt_timeout_seconds=12.5, retry_delays_seconds=delays), _CLI
    )

    stored = world.forges.get(created.forge_id)

    assert stored is not None
    assert (stored.fields.attempt_timeout_seconds, stored.fields.retry_delays_seconds) == (12.5, delays)


def test_an_edit_stores_the_call_timing_and_an_explicit_none_clears_it(world: _World) -> None:
    forge = world.ghe()

    timed = world.authoring.edit_forge(forge, ForgeEdit(attempt_timeout_seconds=7.0, retry_delays_seconds=()), _CLI)
    stored = world.forges.get(forge.forge_id)
    assert stored is not None and stored == timed
    assert (stored.fields.attempt_timeout_seconds, stored.fields.retry_delays_seconds) == (7.0, ())

    world.authoring.edit_forge(stored, ForgeEdit(attempt_timeout_seconds=None, retry_delays_seconds=None), _CLI)
    cleared = world.forges.get(forge.forge_id)
    assert cleared is not None
    assert (cleared.fields.attempt_timeout_seconds, cleared.fields.retry_delays_seconds) == (None, None)
    assert cleared.revision == forge.revision + 2


def test_an_origin_another_forge_holds_is_refused_naming_it(world: _World) -> None:
    world.ghe()
    with pytest.raises(ForgeOriginTaken, match="forge ghe"):
        world.authoring.create_forge("other", None, "github", ForgeFields(f"{_GHE}/", None), _CLI)
    other = world.authoring.create_forge("other", None, "github", ForgeFields("https://ghe2.acme.internal", None), _CLI)
    with pytest.raises(ForgeOriginTaken, match="forge ghe"):
        world.authoring.edit_forge(other, ForgeEdit(api_base=_GHE), _CLI)


def test_a_forge_an_enabled_record_names_is_refused_retirement_naming_it(world: _World) -> None:
    forge = world.ghe()
    repo = world.authoring.create_repository(
        "demo", None, _REPO.on(forge.forge_id, credential_id=world.credential_id(forge)), _CLI
    )
    with pytest.raises(ForgeInUse) as caught:
        world.authoring.retire_forge(forge, _CLI)
    assert RecordRef(RecordKind.REPOSITORY, repo.repository_id, "demo") in caught.value.referrers
    world.authoring.retire_repository(repo, _CLI)
    world.retire_credentials(forge)
    retired = world.authoring.retire_forge(forge, _CLI)
    assert world.forges.get(forge.forge_id) == retired and retired.retired


def test_enabling_a_record_whose_forge_is_retired_is_refused_naming_it(world: _World) -> None:
    forge = world.ghe()
    repo = world.authoring.create_repository(
        "demo", None, _REPO.on(forge.forge_id, credential_id=world.credential_id(forge)), _CLI
    )
    repo = world.authoring.retire_repository(repo, _CLI)
    credential = world.retire_credentials(forge)
    forge = world.authoring.retire_forge(forge, _CLI)
    with pytest.raises(ForgeRetired, match="forge ghe"):
        world.authoring.enable_repository(repo, _CLI)
    world.authoring.enable_forge(forge, _CLI)
    world.authoring.enable_credential(credential, _CLI)
    assert not world.authoring.enable_repository(repo, _CLI).retired


def test_a_write_naming_a_retired_forge_is_refused(world: _World) -> None:
    ghe = world.ghe()
    fields = _REPO.on(ghe.forge_id, credential_id=world.credential_id(ghe))
    world.retire_credentials(ghe)
    forge = world.authoring.retire_forge(ghe, _CLI)
    with pytest.raises(ForgeUnavailable):
        world.authoring.create_repository("demo", None, fields, _CLI)
    with pytest.raises(ForgeUnavailable, match="forge ghe is retired"):
        world.authoring.create_repository_naming("demo", None, _REPO, ForgeChoice(forge="ghe", named=forge), _CLI)


def test_a_record_created_naming_no_forge_is_refused(world: _World) -> None:
    world.ghe()
    with pytest.raises(ForgeRequired):
        world.authoring.create_repository_naming("demo", None, _REPO, ForgeChoice(), _CLI)
    with pytest.raises(ForgeRequired):
        world.authoring.create_work_source_naming("demo", None, _SOURCE, ForgeChoice(), _CLI)
    assert world.repos.list_all(include_retired=True) == []
    assert world.sources.list_all(include_retired=True) == []


def test_an_address_field_is_refused_naming_the_forge_holding_its_origin_and_writes_nothing(world: _World) -> None:
    world.ghe()
    choice = ForgeChoice(moved=(MovedField("forge_api_url", "https://GHE.acme.internal/api/v3/"),))
    with pytest.raises(FieldMovedToForge, match="forge ghe"):
        world.authoring.create_repository_naming("demo", None, _REPO, choice, _CLI)
    assert world.repos.list_all(include_retired=True) == []
    assert [forge.slug for forge in world.forges.list_all(include_retired=True)] == ["ghe"]


def test_an_address_field_on_an_edit_is_refused_naming_the_records_forge(world: _World) -> None:
    forge = world.ghe()
    source = world.authoring.create_work_source_naming(
        "demo", None, _SOURCE, ForgeChoice(forge="ghe", named=forge), _CLI, credential=world.credential(forge)
    )
    choice = ForgeChoice(moved=(MovedField("api_base", GITHUB_API_BASE),))
    with pytest.raises(FieldMovedToForge, match="forge ghe"):
        world.authoring.edit_work_source_naming(source, WorkSourceEdit(annotate=True), choice, _CLI)
    assert world.sources.get(source.work_source_id) == source


def test_a_repository_edit_names_its_forge_by_id_in_the_change_log(world: _World) -> None:
    ghe, github = (
        world.ghe(),
        world.authoring.create_forge("github", "GitHub", "github", ForgeFields(GITHUB_API_BASE, None), _CLI),
    )
    repo = world.authoring.create_repository(
        "demo", None, _REPO.on(ghe.forge_id, credential_id=world.credential_id(ghe)), _CLI
    )
    world.authoring.edit_repository(
        repo, RepositoryEdit(forge_id=github.forge_id, credential_id=world.credential_id(github)), _CLI
    )
    (row, _) = world.log.page(before=None, limit=2, record_kind=RecordKind.REPOSITORY, record_key=repo.repository_id)
    assert row.diff[0] == FieldChange("forge", ghe.forge_id, github.forge_id)


def test_a_work_source_naming_its_forge_needs_one_of_its_providers_kind(world: _World) -> None:
    forge = world.ghe()
    source = world.authoring.create_work_source_naming(
        "demo", None, _SOURCE, ForgeChoice(forge="ghe", named=forge), _CLI, credential=world.credential(forge)
    )
    assert source.fields.forge_id == forge.forge_id
    with pytest.raises(ForgeUnavailable, match="forge nope is unknown"):
        world.authoring.create_work_source_naming("other", None, _SOURCE, ForgeChoice(forge="nope"), _CLI)
