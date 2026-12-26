"""``ConfigApplication`` — the apply use case, driven at its seam with an injected clock (component tier, wired hub):
a real apply mints its apply id and its records' ids from the clock, and a dry run mints no apply id and commits
nothing."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_tenant,
    ensure_fixture_credential,
    first_color,
    fixture_credential,
    hub_store_connections,
    seed_forge,
)
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.ids import Id
from winter_fleet.hub.domain.cadence.ports import IReadCadenceRepository
from winter_fleet.hub.domain.config.authoring import ConfigAuthoring
from winter_fleet.hub.domain.config.changes import IReadConfigChanges
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository
from winter_fleet.hub.domain.config.forge_resolution import ForgeChoice
from winter_fleet.hub.domain.config.forges import IReadForgeRepository
from winter_fleet.hub.domain.config.repositories import IReadRepositoryRecordRepository, RepositoryDraft, RepositoryEdit
from winter_fleet.hub.domain.config.secrets import ISecretCatalog
from winter_fleet.hub.domain.config.work_sources import IReadWorkSourceRepository
from winter_fleet.hub.domain.config_apply.entries import DeclaredRepository, DocumentEntries
from winter_fleet.hub.domain.config_apply.service import ConfigApplication
from winter_fleet.hub.domain.config_apply.verbs import Applier
from winter_fleet.hub.domain.garden.routines import IReadRoutineRepository, IReadRoutineScopeRepository
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository
from winter_fleet.hub.domain.graph.model import IReadGraphRepository
from winter_fleet.hub.domain.projects.declarations import ProjectDeclaration
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, ProjectEdit
from winter_fleet.hub.store.internal.project_position_store import ProjectPositionStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore

_AT = datetime(2031, 5, 6, 7, 8, 9, tzinfo=UTC)

_ENTRIES = DocumentEntries(
    repositories=(
        DeclaredRepository(
            slug="blizzard",
            name=None,
            draft=RepositoryDraft(owner="acme", repo="blizzard", base_branch="master"),
            edit=RepositoryEdit(),
            forge=ForgeChoice(forge="github"),
            credential=fixture_credential("github"),
        ),
    ),
    projects=(ProjectDeclaration(slug="web", edit=ProjectEdit(name="Web"), sources=None, repositories=("blizzard",)),),
)


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, repositories=(), link=False)
    seed_forge(hub.engine, "https://api.github.com")
    ensure_fixture_credential(hub.client, "github")
    return hub


def _application(hub: HubHarness, clock: FixedClock) -> ConfigApplication:
    connections = hub_store_connections(hub.engine)
    return ConfigApplication(
        authoring=hub.default_adapter(ConfigAuthoring),
        forges=hub.default_adapter(IReadForgeRepository),
        credentials=hub.default_adapter(IReadCredentialRepository),
        links=hub.default_adapter(IReadProjectLinks),
        positions=hub.default_adapter(ProjectPositionStore),
        scopes=hub.default_adapter(IReadScopeRepository),
        routines=hub.default_adapter(IReadRoutineRepository),
        routine_scopes=hub.default_adapter(IReadRoutineScopeRepository),
        cadences=hub.default_adapter(IReadCadenceRepository),
        graphs=hub.default_adapter(IReadGraphRepository),
        secrets=hub.default_adapter(ISecretCatalog),
        tenant_id=default_tenant(hub.engine),
        urgencies=UrgencyStore(connections),
        urgency_order=UrgencyOrderStore(connections),
        tenant_settings=TenantSettingsStore(connections),
        pick=first_color,
        clock=clock,
    )


def _operator(hub: HubHarness) -> Applier:
    """An applier holding every verb everywhere, who may name every record."""
    return Applier(
        user_id="operator",
        holds=lambda verb, project_id: True,
        projects=hub.default_adapter(IReadProjectRepository),
        repositories=hub.default_adapter(IReadRepositoryRecordRepository),
        work_sources=hub.default_adapter(IReadWorkSourceRepository),
    )


def test_a_real_apply_mints_its_apply_id_and_record_ids_from_the_clock(hub: HubHarness) -> None:
    applied = _application(hub, FixedClock(_AT)).apply(_ENTRIES, applier=_operator(hub), dry_run=False)

    assert applied.apply_id is not None
    minted = Id.parse(applied.apply_id)
    assert minted is not None and minted.minted_at == _AT
    (repository,) = hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=True)
    repository_id = Id.parse(repository.repository_id)
    assert repository_id is not None and repository_id.minted_at == _AT
    (credential,) = hub.default_adapter(IReadCredentialRepository).list_all(include_retired=True)
    assert repository.fields.credential_id == credential.credential_id
    changes = hub.default_adapter(IReadConfigChanges).page(
        before=None, limit=50, record_kind=None, record_key=None, project_id=None
    )
    assert {change.record_kind.value for change in changes if change.apply_id == applied.apply_id} == {
        "repository",
        "project",
        "project_repository_link",
    }
    assert {(o.kind.value, o.key) for o in applied.outcomes} >= {("repository", "blizzard"), ("project", "web")}


def test_a_dry_run_mints_no_apply_id_and_rolls_back(hub: HubHarness) -> None:
    before = hub.default_adapter(IReadConfigChanges).count(record_kind=None, record_key=None, project_id=None)

    applied = _application(hub, FixedClock(_AT)).apply(_ENTRIES, applier=_operator(hub), dry_run=True)

    assert applied.apply_id is None
    assert [(o.kind.value, o.key, o.op.value if o.op else None) for o in applied.outcomes] == [
        ("repository", "blizzard", "create"),
        ("project", "web", "create"),
        ("project_repository_link", "web/blizzard", "create"),
    ]
    assert hub.default_adapter(IReadRepositoryRecordRepository).list_all(include_retired=True) == []
    assert [forge.slug for forge in hub.default_adapter(IReadForgeRepository).list_all(include_retired=True)] == [
        "github"
    ]
    assert hub.default_adapter(IReadConfigChanges).count(record_kind=None, record_key=None, project_id=None) == before
