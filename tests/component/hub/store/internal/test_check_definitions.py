"""The tenant snapshot joins only standing owners, independently of ordinary record revisions."""

from pathlib import Path

import pytest

from tests.support.scaffolding import OP, HubHarness, build_hub, default_project, scoped_connections
from winter_fleet.foundation.clock import IClock
from winter_fleet.hub.domain.config.changes import ChangeOp, ConfigChange, IReadConfigChanges, RecordKind
from winter_fleet.hub.domain.config.check_definitions import (
    CheckAuthoring,
    CheckConfigurationError,
    CheckEdit,
    CheckNotFound,
    CheckOwner,
    Definition,
    IReadCheckRepository,
    IWriteCheckRepository,
    ProjectChecks,
    checks_owner_lock,
)
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, IHubTransactions
from winter_fleet.hub.store.schema import projects


def _snapshot(hub: HubHarness, project: str) -> ProjectChecks:
    checks = hub.default_adapter(IReadCheckRepository)
    with hub.default_adapter(IHubReadUnits).read() as tx:
        return checks.for_project(project, tx)


def test_snapshot_tracks_membership_and_preserves_collections_across_ordinary_edits(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    client = hub.client
    project = default_project(hub.engine)
    repo = client.get("/api/repositories/acme-widget").json()["repository_id"]
    link_path = "/api/projects/default/repository-links/acme-widget"
    repository = CheckOwner(repository_id=repo)
    link = CheckOwner(project, repo)
    workspace = CheckOwner(project)
    authoring = hub.default_adapter(CheckAuthoring)
    checks = hub.default_adapter(IReadCheckRepository)
    for owner, cmd in ((repository, "default"), (link, "override"), (workspace, "workspace")):
        authoring.edit(owner, CheckEdit(0, definition=Definition("test", cmd)), OP)
    authoring.edit(repository, CheckEdit(1, definition=Definition("build", "make", "changed")), OP)
    initial = _snapshot(hub, project)
    assert initial.repositories[0].inherited
    assert initial.repositories[0].base_branch == "main"
    assert client.patch("/api/projects/default", json={"name": "Project"}).json()["revision"] == 2
    assert client.patch("/api/repositories/acme-widget", json={"name": "Project"}).json()["revision"] == 2
    assert client.patch(link_path, json={"base_branch": "release"}).json()["revision"] == 2
    current = _snapshot(hub, project)
    assert current.workspace[0].command == "workspace"
    (target,) = current.repositories
    assert target.repository_name == "Project"
    assert target.base_branch == "release" and not target.inherited
    assert [(row.slug, row.command, row.source) for row in target.checks] == [
        ("build", "make", "repository"),
        ("test", "override", "link"),
    ]
    assert [checks.get(owner).revision for owner in (workspace, repository, link)] == [1, 2, 1]
    assert client.post(link_path + "/retire").status_code == 200
    assert _snapshot(hub, project) == ProjectChecks(current.workspace, ())
    with pytest.raises(CheckNotFound):
        checks.get(link)
    assert client.put(link_path).status_code == 200
    assert _snapshot(hub, project) == current
    assert client.post("/api/repositories/acme-widget/retire").status_code == 200
    assert _snapshot(hub, project).repositories == ()
    for owner in (repository, link):
        with pytest.raises(CheckNotFound):
            authoring.edit(owner, CheckEdit(1, slug="test"), OP)
    assert client.post("/api/repositories/acme-widget/enable").status_code == 200
    assert _snapshot(hub, project) == current


def test_rollback_discards_local_definition_revision_and_history(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    owner = CheckOwner(project)
    checks = hub.default_adapter(IWriteCheckRepository)
    history = hub.default_adapter(IReadConfigChanges)
    before = checks.get(owner)
    edit = CheckEdit(before.revision, definition=Definition("test", "private"))
    kind = RecordKind.WORKSPACE_CHECKS
    change = ConfigChange.of(
        OP, kind, project, 1, ChangeOp.EDIT, edit.diff(before), hub.default_adapter(IClock).now(), project_id=project
    )
    with pytest.raises(RuntimeError, match="abort"), hub.default_adapter(IHubTransactions).begin() as tx:
        tx = tx.lock_set(keys=[checks_owner_lock(owner)])
        current = checks.for_update(owner, tx)
        saved = checks.replace_local(owner, current.revision, edit.apply(current, owner.scope()), change, tx)
        assert saved.revision == 1
        raise RuntimeError("abort")
    assert checks.get(owner) == before
    assert history.count(record_kind=kind, record_key=project) == 0


def test_unlinked_project_corruption_and_tenant_isolation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, link=False)
    project = default_project(hub.engine)
    assert _snapshot(hub, project) == ProjectChecks((), ())
    other = hub.add_tenant("other")
    foreign = hub.resolve(other.tenant, IReadCheckRepository)
    with hub.resolve(other.tenant, IHubReadUnits).read() as tx, pytest.raises(CheckNotFound):
        foreign.for_project(project, tx)
    with pytest.raises(CheckNotFound):
        hub.resolve(other.tenant, CheckAuthoring).edit(
            CheckOwner(project), CheckEdit(0, definition=Definition("x", "y")), OP
        )
    store = scoped_connections(hub.engine, hub.tenant)
    with store.write("damage") as conn:
        conn.execute(store.update(projects).where(projects.c.project_id == project).values(check_definitions="invalid"))
    with pytest.raises(CheckConfigurationError):
        _snapshot(hub, project)
