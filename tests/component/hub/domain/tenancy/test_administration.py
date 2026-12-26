"""Tenant administration driven through the hub's wired service: a tenant is created whole in one transaction — its
row, the packaged graphs, its ``hub`` sequence, its ``default`` project, its ``standard`` urgency and the settings naming
it the default, and its first admin — or not at all; it is
usable, and the hub's in-memory set of open tenants knows it, the moment its creation commits; its default project is
an ordinary project, drawing from the ``hub`` source and renamed like any other; names are labels of 1 to 64
characters with no leading or trailing whitespace; a rename reaches the in-memory set; the list shows every tenant
with its state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
import structlog

from tests.support.config_inputs import HUB_FLAGS
from tests.support.scaffolding import (
    TEST_HUB_ACTIONS,
    HubHarness,
    build_hub,
    close_tenant,
    default_tenant,
    first_color,
    hub_level_connections,
    scoped_connections,
    seed_user,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.instants import as_utc
from winter_fleet.foundation.project_colors import ProjectColor
from winter_fleet.foundation.tenants import TenantState
from winter_fleet.hub.auth.errors import RepoErrorFactory
from winter_fleet.hub.auth.internal.identity_transaction import IdentityTransactions
from winter_fleet.hub.auth.internal.membership_repository import MembershipRepository
from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.graph.model import IReadGraphRepository, IWriteGraphRepository
from winter_fleet.hub.domain.kernel.hub_source import RESERVED_HUB_SOURCE_NAME
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.projects.authoring import ProjectAuthoring
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import IReadProjectRepository, Project, ProjectEdit, ProjectSlug
from winter_fleet.hub.domain.tenancy.administration import (
    TenantAdministration,
    TenantAdminUnknown,
    TenantNameRefused,
)
from winter_fleet.hub.domain.urgency.model import Urgency
from winter_fleet.hub.graph_sync.wiring import packaged_minter
from winter_fleet.hub.graphs import PACKAGED, GraphFile
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.store import schema
from winter_fleet.hub.store.errors import HubStoreErrorFactory
from winter_fleet.hub.store.internal.tenant_admin_store import TenantAdministrationStore
from winter_fleet.hub.store.internal.tenant_settings_store import TenantSettingsStore
from winter_fleet.hub.store.internal.urgency_store import UrgencyOrderStore, UrgencyStore
from winter_fleet.hub.store.transactions import HubTransactions
from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION, StoreScope, TenantId, UnknownTenant

_PACKAGED_NAMES = sorted(GraphFile(path).doc.name for path in PACKAGED.paths)


class _Interrupted(Exception):
    pass


def _row_counts(hub: HubHarness) -> dict[str, int]:
    with hub.engine.connect() as conn:
        conn = conn.execution_options(**{HUB_SCOPED_OPTION: True})
        return {
            table.name: conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()
            for table in (
                schema.tenants,
                schema.graphs,
                schema.work_item_sequence,
                schema.projects,
                schema.project_former_slugs,
                schema.config_changes,
                schema.membership_facts,
                schema.urgencies,
                schema.urgency_positions,
                schema.tenant_settings,
            )
        }


def _hub_sequence(hub: HubHarness, tenant: TenantId) -> list[tuple[str, int]]:
    seq = schema.work_item_sequence.c
    with hub.engine.connect() as conn:
        rows = conn.execute(sa.select(seq.source, seq.next_ref).where(seq.tenant_id == tenant)).all()
    return [(row.source, row.next_ref) for row in rows]


def _graph_names(hub: HubHarness, tenant: TenantId) -> list[str]:
    return sorted({g.name for g in hub.resolve(tenant, IReadGraphRepository).list_summaries()})


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path)
    default_tenant(hub.engine)
    return hub


def test_a_created_tenant_starts_with_the_packaged_graphs_and_its_hub_sequence_at_one(hub: HubHarness) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")

    assert created.tenant_id.startswith("ten_")
    assert (created.name, created.created_by, created.state) == ("acme", "usr_creator", TenantState.OPEN)
    assert _graph_names(hub, created.tenant_id) == _PACKAGED_NAMES
    assert _hub_sequence(hub, created.tenant_id) == [("hub", 1)]


def _projects_and_changes(hub: HubHarness, tenant: TenantId) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    p, c = schema.projects.c, schema.config_changes.c
    with hub.engine.connect() as conn:
        projects = conn.execute(
            sa.select(p.project_id, p.slug, p.name, p.description, p.revision).where(p.tenant_id == tenant)
        ).all()
        changes = conn.execute(
            sa.select(c.record_kind, c.record_key, c.project_id, c.actor, c.door, c.op, c.revision).where(
                c.tenant_id == tenant
            )
        ).all()
    return [tuple(row) for row in projects], [tuple(row) for row in changes]


@pytest.mark.parametrize("door", [Door.API, Door.CLI])
def test_a_created_tenant_holds_its_default_project_created_by_its_creator_through_the_door(
    hub: HubHarness, door: Door
) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator", door=door)

    [project], changes = _projects_and_changes(hub, created.tenant_id)
    project_id = project[0]
    assert project_id.startswith("proj_")
    assert project[1:] == ("default", "Default", "", 1)
    assert sorted(changes) == sorted(
        [
            ("project", project_id, project_id, "usr_creator", door.value, "create", 1),
            ("urgency", _standard(hub, created.tenant_id).urgency_id, None, "usr_creator", door.value, "create", 1),
            ("tenant_settings", created.tenant_id, None, "usr_creator", door.value, "create", 1),
        ]
    )


def _standard(hub: HubHarness, tenant: TenantId) -> Urgency:
    standard = UrgencyStore(scoped_connections(hub.engine, tenant)).get_by_slug("standard")
    assert standard is not None
    return standard


def test_a_created_tenant_holds_standard_first_in_its_order_and_its_settings_name_it_the_default(
    hub: HubHarness,
) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")

    connections = scoped_connections(hub.engine, created.tenant_id)
    standard = _standard(hub, created.tenant_id)
    assert (standard.name, standard.color, standard.emoji, standard.icon, standard.retired) == (
        "standard",
        ProjectColor.SLATE,
        None,
        None,
        False,
    )
    order = UrgencyOrderStore(connections).order()
    assert [(p.urgency_id, p.position) for p in order.placed] == [(standard.urgency_id, 0.0)]
    settings = TenantSettingsStore(connections).get()
    assert settings is not None
    assert (settings.default_urgency_id, settings.revision) == (standard.urgency_id, 1)


def test_a_created_tenants_default_project_is_stored_with_a_palette_color(hub: HubHarness) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")

    assert _default_project(hub, created.tenant_id).color in set(ProjectColor)


def _default_project(hub: HubHarness, tenant: TenantId) -> Project:
    project = hub.resolve(tenant, IReadProjectRepository).get_by_slug(ProjectSlug.parse("default"))
    assert project is not None
    return project


def test_a_created_tenant_reads_its_default_project_the_moment_its_creation_commits(hub: HubHarness) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")

    projects = hub.resolve(created.tenant_id, IReadProjectRepository).list_all()

    assert [(p.slug, p.name, p.description, p.revision, p.created_at) for p in projects] == [
        ("default", "Default", "", 1, created.created_at)
    ]


def test_two_tenants_each_hold_a_default_project_of_their_own(hub: HubHarness) -> None:
    acme = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")
    bravo = hub.resolve_hub(TenantAdministration).create("bravo", admin_user_id=None, by="usr_creator")

    held = {tenant: _default_project(hub, tenant).project_id for tenant in (acme.tenant_id, bravo.tenant_id)}

    assert len(set(held.values())) == 2
    for tenant, project_id in held.items():
        assert [p.project_id for p in hub.resolve(tenant, IReadProjectRepository).list_all()] == [project_id]


def test_the_default_project_draws_from_the_hub_source_with_no_stored_link(hub: HubHarness) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")
    project = _default_project(hub, created.tenant_id)
    links = hub.resolve(created.tenant_id, IReadProjectLinks)

    assert links.linked_at(project.project_id, RESERVED_HUB_SOURCE_NAME, hub.clock.now())
    assert links.sources_of(project.project_id) == []
    with hub.engine.connect() as conn:
        stored = conn.execute(
            sa.select(sa.func.count())
            .select_from(schema.project_source_links)
            .where(schema.project_source_links.c.tenant_id == created.tenant_id)
        ).scalar_one()
    assert stored == 0


def test_the_default_project_is_renamed_and_its_slug_moved_like_any_other(hub: HubHarness) -> None:
    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")
    projects = hub.resolve(created.tenant_id, IReadProjectRepository)
    project = _default_project(hub, created.tenant_id)

    edited = hub.resolve(created.tenant_id, ProjectAuthoring).edit(
        project, ProjectEdit(slug="main", name="Main"), ChangeContext(actor="usr_ada", door=Door.API), if_match=1
    )

    assert (edited.project_id, edited.slug, edited.name, edited.revision) == (project.project_id, "main", "Main", 2)
    assert projects.get_by_slug(ProjectSlug.parse("default")) is None
    assert projects.get_by_former_slug(ProjectSlug.parse("default")) == edited
    assert projects.list_all() == [edited]


def test_the_named_admin_is_granted_admin_and_the_creator_nothing(hub: HubHarness) -> None:
    creator = seed_user(hub, username="hal", role=Role.PENDING)
    admin = seed_user(hub, username="ada", role=Role.PENDING)

    named = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=admin.user_id, by=creator.user_id)
    unnamed = hub.resolve_hub(TenantAdministration).create("bravo", admin_user_id=None, by=creator.user_id)

    memberships = hub.resolve_hub(MembershipRepository)
    assert memberships.role_in(named.tenant_id, admin.user_id) is Role.ADMIN
    assert memberships.role_in(named.tenant_id, creator.user_id) is None
    assert memberships.members(unnamed.tenant_id) == []


def test_an_unknown_admin_creates_nothing_though_the_graphs_were_already_minted(hub: HubHarness) -> None:
    before = _row_counts(hub)

    with pytest.raises(TenantAdminUnknown):
        hub.resolve_hub(TenantAdministration).create("acme", admin_user_id="usr_nobody", by="usr_creator")

    assert _row_counts(hub) == before
    assert [t.name for t in hub.resolve_hub(TenantAdministration).list_tenants()] == ["default"]


def test_a_creation_interrupted_after_its_mints_leaves_no_partial_tenant(hub: HubHarness) -> None:
    mint = packaged_minter(hub.clock, YAML_CODEC, TEST_HUB_ACTIONS.catalogue, PACKAGED, HUB_FLAGS)
    minted: list[int] = []

    def mint_then_fail(graphs: IWriteGraphRepository, icons: IWriteMarkIcons) -> None:
        minted.append(len(mint(graphs, icons)))
        raise _Interrupted

    store = hub.resolve_hub(TenantAdministration)
    interrupted = TenantAdministration(
        tenants=TenantAdministrationStore(
            hub_level_connections(hub.engine),
            IdentityTransactions(
                hub_level_connections(hub.engine),
                RepoErrorFactory(structlog.get_logger("test")),
                HubStoreErrorFactory(structlog.get_logger("test")),
            ),
        ),
        units=lambda tenant: HubTransactions(hub_level_connections(hub.engine).scoped(StoreScope(tenant))),
        mint_packaged=mint_then_fail,
        changed=hub.resolve_hub(OpenTenants).refresh,
        pick=first_color,
        clock=hub.clock,
    )
    before = _row_counts(hub)

    with pytest.raises(_Interrupted):
        interrupted.create("acme", admin_user_id=None, by="usr_creator")

    assert minted == [len(_PACKAGED_NAMES)]
    assert _row_counts(hub) == before
    assert [t.name for t in store.list_tenants()] == ["default"]


def test_names_are_labels_never_refused_for_being_taken(hub: HubHarness) -> None:
    first = hub.resolve_hub(TenantAdministration).create("default", admin_user_id=None, by="usr_creator")
    second = hub.resolve_hub(TenantAdministration).create("default", admin_user_id=None, by="usr_creator")

    listed = hub.resolve_hub(TenantAdministration).list_tenants()
    assert first.tenant_id != second.tenant_id
    assert [t.name for t in listed] == ["default", "default", "default"]
    assert {t.tenant_id for t in listed} == {default_tenant(hub.engine), first.tenant_id, second.tenant_id}


_MISSHAPEN_NAMES = pytest.mark.parametrize(
    "name",
    ["", "   ", "\n", " acme", "acme ", "acme\t", "x" * 65],
    ids=["blank", "whitespace-only", "a-line-break", "leading", "trailing", "trailing-tab", "65-characters"],
)


@_MISSHAPEN_NAMES
def test_a_name_without_a_tenant_names_shape_is_refused_and_nothing_is_created(hub: HubHarness, name: str) -> None:
    before = _row_counts(hub)

    with pytest.raises(TenantNameRefused):
        hub.resolve_hub(TenantAdministration).create(name, admin_user_id=None, by="usr_creator")

    assert _row_counts(hub) == before
    assert [t.name for t in hub.resolve_hub(TenantAdministration).list_tenants()] == ["default"]


@_MISSHAPEN_NAMES
def test_a_rename_to_a_name_without_a_tenant_names_shape_is_refused_and_renames_nothing(
    hub: HubHarness, name: str
) -> None:
    admin = hub.resolve_hub(TenantAdministration)
    created = admin.create("acme", admin_user_id=None, by="usr_creator")

    with pytest.raises(TenantNameRefused):
        admin.rename(created.tenant_id, name)

    assert {t.tenant_id: t.name for t in admin.list_tenants()}[created.tenant_id] == "acme"
    assert hub.resolve_hub(OpenTenants).name(created.tenant_id) == "acme"


@pytest.mark.parametrize("name", ["x" * 64, "acme corp", "a"], ids=["64-characters", "an-inner-space", "one-character"])
def test_a_name_of_up_to_64_characters_with_inner_whitespace_is_kept_as_given(hub: HubHarness, name: str) -> None:
    admin = hub.resolve_hub(TenantAdministration)

    created = admin.create(name, admin_user_id=None, by="usr_creator")
    renamed = admin.rename(created.tenant_id, name)

    assert (created.name, renamed.name) == (name, name)
    assert {t.tenant_id: t.name for t in admin.list_tenants()}[created.tenant_id] == name


def test_a_created_tenant_is_usable_and_known_in_memory_the_moment_its_creation_commits(hub: HubHarness) -> None:
    open_tenants = hub.resolve_hub(OpenTenants)
    sole = default_tenant(hub.engine)
    me_before = hub.client.get("/api/me").json()
    assert open_tenants.only() == sole

    created = hub.resolve_hub(TenantAdministration).create("acme", admin_user_id=None, by="usr_creator")

    assert open_tenants.only() is None
    assert open_tenants.name(created.tenant_id) == "acme"
    assert hub.client.get("/api/graphs").status_code == 409
    named = hub.client.get("/api/graphs", headers={"X-Winter-Tenant": created.tenant_id})
    assert named.status_code == 200
    assert sorted({g["name"] for g in named.json()}) == _PACKAGED_NAMES
    me_after = hub.client.get("/api/me").json()
    assert Permission.FLEET_VIEW.value in me_before["permissions"]
    assert Permission.FLEET_VIEW.value not in me_after["permissions"]


def test_a_rename_reaches_the_in_memory_set_and_refuses_a_tenant_that_is_not_open(hub: HubHarness) -> None:
    admin = hub.resolve_hub(TenantAdministration)
    created = admin.create("acme", admin_user_id=None, by="usr_creator")

    renamed = admin.rename(created.tenant_id, "acme-renamed")

    assert (renamed.tenant_id, renamed.name, renamed.state) == (created.tenant_id, "acme-renamed", TenantState.OPEN)
    assert hub.resolve_hub(OpenTenants).name(created.tenant_id) == "acme-renamed"
    with pytest.raises(UnknownTenant):
        admin.rename(TenantId("ten_00000000000000000000000000"), "nobody")


def test_the_list_shows_a_tenant_whose_deletion_is_underway_as_deleting(hub: HubHarness) -> None:
    admin = hub.resolve_hub(TenantAdministration)
    created = admin.create("acme", admin_user_id=None, by="usr_creator")
    close_tenant(hub.engine, created.tenant_id, by="usr_x", at=created.created_at)

    listed = {t.tenant_id: t for t in admin.list_tenants()}

    assert listed[created.tenant_id].state is TenantState.DELETING
    closed_at = listed[created.tenant_id].closed_at
    assert closed_at is not None and as_utc(closed_at) == created.created_at
    assert listed[default_tenant(hub.engine)].closed_at is None
    assert as_utc(listed[created.tenant_id].created_at) == created.created_at
    assert listed[default_tenant(hub.engine)].state is TenantState.OPEN
    with pytest.raises(UnknownTenant):
        admin.rename(created.tenant_id, "acme-again")
    assert hub.process.tenants.open(StoreScope(default_tenant(hub.engine))) is not None
