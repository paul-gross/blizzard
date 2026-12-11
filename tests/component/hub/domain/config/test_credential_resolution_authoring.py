"""Repositories and work sources acting with credentials over the real stores: the credential a write names used and
its secret mirrored, a write naming none or sending a secret field refused writing nothing, a retired credential
refused, a credential's secret edit mirrored into every record acting with it, and a credential edit judged against
the landing policy of a repository acting with it; the hub invariants holding after each write (component tier,
migrated sqlite-on-disk)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from blizzard.foundation.clock import FixedClock
from blizzard.foundation.landing_policy import LandingPolicy
from blizzard.foundation.store.engine import create_engine_from_url
from blizzard.hub.domain.config.authoring import ConfigAuthoring
from blizzard.hub.domain.config.changes import ChangeContext, ChangeOp, Door, FieldChange, RecordKind
from blizzard.hub.domain.config.credential_naming import CredentialConflict, CredentialUnavailable
from blizzard.hub.domain.config.credential_resolution import CredentialChoice, FieldMovedToCredential
from blizzard.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialDraft,
    CredentialEdit,
)
from blizzard.hub.domain.config.errors import ConfigFieldError
from blizzard.hub.domain.config.forge_resolution import ForgeChoice
from blizzard.hub.domain.config.forges import ConfiguredForge, ForgeFields
from blizzard.hub.domain.config.repositories import ConfiguredRepository, RepositoryDraft, RepositoryEdit
from blizzard.hub.domain.config.secrets import SecretName
from blizzard.hub.domain.config.work_sources import WorkSourceDraft
from blizzard.hub.secrets import hub_key_provider
from blizzard.hub.store.internal.config_change_store import ConfigChangeStore
from blizzard.hub.store.internal.credential_record_store import CredentialRecordStore
from blizzard.hub.store.internal.repository_record_store import RepositoryRecordStore
from blizzard.hub.store.internal.work_source_record_store import WorkSourceRecordStore
from blizzard.tools.invariants import hub_invariants
from tests.support.scaffolding import OP, config_authoring, hub_store_connections, migrated_hub_at

_NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=UTC)
_API = ChangeContext(actor="alice", door=Door.API)
_GHE = "https://ghe.acme.internal/api/v3"


def _repo(repo: str, *, policy: LandingPolicy = LandingPolicy.MERGE_ON_CHECKS) -> RepositoryDraft:
    return RepositoryDraft(owner="acme", repo=repo, base_branch="main", secret_name=None, landing_policy=policy)


_SOURCE = WorkSourceDraft("github", "acme/demo", annotate=False, secret=None)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine: Engine = create_engine_from_url(db_url)
        connections = hub_store_connections(self.engine)
        self.credentials = CredentialRecordStore(connections)
        self.repositories = RepositoryRecordStore(connections)
        self.sources = WorkSourceRecordStore(connections)
        self.log = ConfigChangeStore(connections)
        keys = hub_key_provider({}, data_dir=tmp_path / "data")
        self.authoring: ConfigAuthoring = config_authoring(self.engine, keys=keys, clock=FixedClock(_NOW))
        for name in ("gh", "gh2"):
            self.authoring.create_secret(SecretName.parse(name), f"tok-{name}", OP)
        self.forge: ConfiguredForge = self.authoring.create_forge(
            "ghe", "Acme GHE", "github", ForgeFields(_GHE, None), _API
        )
        self.on_forge = ForgeChoice(forge="ghe", named=self.forge)

    def repository(self, repo: str = "demo", **kwargs: Any) -> ConfiguredRepository:
        credential: CredentialChoice | None = kwargs.pop("credential", None)
        if credential is None:
            held = self.credentials.list_all(include_retired=True)
            named = held[0] if held else self.credential()
            credential = CredentialChoice(credential=named.slug, named=named)
        return self.authoring.create_repository_naming(
            repo, None, _repo(repo, **kwargs), self.on_forge, _API, credential=credential
        )

    def credential(self, *, slug: str = "deploy", secret: str = "gh", **settings: object) -> ConfiguredCredential:
        draft = CredentialDraft(slug, None, self.forge.forge_id, "github.token", secret, settings)
        return self.authoring.create_credential(draft, _API)

    def changes(self, kind: RecordKind, key: str) -> list[tuple[ChangeOp, tuple[FieldChange, ...]]]:
        rows = self.log.page(before=None, limit=20, record_kind=kind, record_key=key)
        return [(row.op, row.diff) for row in reversed(rows)]

    def violations(self) -> list[str]:
        return [f"{v.invariant}: {v.detail}" for v in hub_invariants(self.engine).run()]


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def test_a_create_naming_no_credential_is_refused_at_credential_writing_nothing(world: _World) -> None:
    with pytest.raises(ConfigFieldError) as caught:
        world.authoring.create_repository_naming("demo", None, _repo("demo"), world.on_forge, _API)
    assert caught.value.field == "credential"
    with pytest.raises(ConfigFieldError):
        world.authoring.create_work_source_naming("acme", None, _SOURCE, world.on_forge, _API)

    assert world.repositories.list_all(include_retired=True) == []
    assert world.sources.list_all(include_retired=True) == []
    assert world.credentials.list_all(include_retired=True) == []


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside-credential"])
def test_a_secret_field_is_refused_at_itself_and_writes_nothing(world: _World, beside: bool) -> None:
    deploy = world.credential()
    named = CredentialChoice(credential="deploy", named=deploy) if beside else CredentialChoice()
    with pytest.raises(FieldMovedToCredential) as caught:
        world.repository(credential=CredentialChoice(named.credential, named.named, moved=("secret_name",)))
    assert (caught.value.code, caught.value.field) == ("field_moved_to_credential", "secret_name")
    record = world.repository()

    with pytest.raises(FieldMovedToCredential):
        world.authoring.edit_repository_naming(
            record, RepositoryEdit(), ForgeChoice(), _API, credential=CredentialChoice(moved=("secret_name",))
        )

    assert world.repositories.list_all(include_retired=True) == [record]
    assert world.credentials.list_all(include_retired=True) == [deploy]


def test_a_credential_named_by_slug_is_used_and_its_secret_mirrored(world: _World) -> None:
    deploy = world.credential(secret="gh2")
    named = CredentialChoice(credential="deploy", named=deploy)

    record = world.repository(credential=named)

    assert (record.fields.credential_id, record.fields.secret_name) == (deploy.credential_id, "gh2")
    assert world.credentials.list_all(include_retired=True) == [deploy]
    assert world.violations() == []


def test_a_retired_credential_is_refused_unavailable(world: _World) -> None:
    retired = world.authoring.retire_credential(world.credential(), _API)

    with pytest.raises(CredentialUnavailable, match="credential deploy is retired") as caught:
        world.repository(credential=CredentialChoice(credential="deploy", named=retired))

    assert caught.value.code == "credential_unavailable"
    assert world.repositories.list_all(include_retired=True) == []
    assert len(world.credentials.list_all(include_retired=True)) == 1


def test_a_linked_repository_s_secret_moved_without_naming_a_credential_is_refused(world: _World) -> None:
    record = world.repository()

    with pytest.raises(CredentialConflict):
        world.authoring.edit_repository(record, RepositoryEdit(secret_name="gh2"), _API)

    assert world.repositories.get(record.repository_id) == record


def test_a_credential_s_secret_edit_rewrites_every_referrer_s_mirror_with_its_own_change_row(world: _World) -> None:
    active = world.repository()
    retired = world.authoring.retire_repository(world.repository("old"), _API)
    (credential,) = world.credentials.list_all(include_retired=True)
    source = world.authoring.create_work_source_naming(
        "acme", None, _SOURCE, world.on_forge, _API, credential=CredentialChoice(credential="deploy", named=credential)
    )

    edited = world.authoring.edit_credential(credential, CredentialEdit(secret_name="gh2"), _API)

    assert edited.authority == "secret/gh2"
    for before in (active, retired):
        after = world.repositories.get(before.repository_id)
        assert after is not None
        assert (after.fields.secret_name, after.revision, after.retired) == ("gh2", before.revision + 1, before.retired)
        assert world.changes(RecordKind.REPOSITORY, before.repository_id)[-1] == (
            ChangeOp.EDIT,
            (FieldChange("secret_name", "gh", "gh2"),),
        )
    mirrored = world.sources.get(source.work_source_id)
    assert mirrored is not None and (mirrored.fields.secret, mirrored.revision) == ("gh2", source.revision + 1)
    assert world.changes(RecordKind.WORK_SOURCE, source.work_source_id)[-1] == (
        ChangeOp.EDIT,
        (FieldChange("secret", "gh", "gh2"),),
    )
    assert world.violations() == []


def test_a_fine_grained_edit_behind_a_merge_on_checks_repository_is_accepted(world: _World) -> None:
    world.repository()
    (credential,) = world.credentials.list_all(include_retired=True)

    edited = world.authoring.edit_credential(credential, CredentialEdit(settings={"variant": "fine-grained"}), _API)

    assert edited.fields.settings == {"variant": "fine-grained"}
    assert world.violations() == []


def test_a_fine_grained_credential_behind_merge_on_checks_is_accepted_at_repository_create(world: _World) -> None:
    fine = world.credential(variant="fine-grained")

    created = world.repository(credential=CredentialChoice(credential="deploy", named=fine))

    assert created.fields.landing_policy is LandingPolicy.MERGE_ON_CHECKS
    assert created.fields.credential_id == fine.credential_id
    assert world.violations() == []
