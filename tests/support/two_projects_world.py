"""A hub store holding two projects that share nothing but the tenant: ``winter``, which a member is granted, and
``blizzard``, whose every id, slug and name is a marker a caller without it must never read."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx2

from tests.support.reach_seeds import builtin_role, seed_member_with
from tests.support.scaffolding import (
    FIXTURE_FORGE_SECRET,
    FIXTURE_FORGE_URL,
    FakeWorkSource,
    HubHarness,
    RepositorySeed,
    build_hub,
    chunk_unit,
    default_project,
    hub_store_connections,
    link_project,
    scoped_connections,
    seed_fake_work_sources,
    seed_project,
    seed_runner,
    seed_session,
    seed_user,
    seed_work_item,
)
from winter_fleet.auth_core import Role
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.delivery.flows import FlowResource
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store.internal.flow_store import FlowStore

RUNNER_ID = "rn_borealis"
RUNNER_NAME = "borealis-builder"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


@dataclass(frozen=True)
class ProjectRows:
    """One project's rows, each by the id its routes name it by."""

    project: str
    slug: str
    source: str
    repository: str
    #: The chunk that points at the configured source's item.
    chunk: str
    #: The hub item a person filed, and the chunk it minted.
    item: str
    item_chunk: str
    #: The hub item the fleet filed from this project's own chunk.
    fleet_item: str
    #: Every string naming the project or one of its rows.
    markers: frozenset[str]
    #: The submission of ``chunk`` and the flow it holds, once :func:`submitted`.
    submission: str = ""
    flow: str = ""


@dataclass(frozen=True)
class TwoProjects:
    hub: HubHarness
    #: The headers signing in a superuser, a member holding ``guest`` in ``winter`` alone, and one holding it across the
    #: tenant.
    admin: dict[str, str]
    member: dict[str, str]
    guest: dict[str, str]
    winter: ProjectRows
    blizzard: ProjectRows
    #: The ``winter`` item the fleet filed from ``blizzard``'s chunk.
    crossing_item: str
    graph: str
    urgency: str
    icon: str
    #: The strings naming the tenant's own records: its runner, forge, credential and secret.
    tenant_markers: frozenset[str]

    def get(self, path: str, headers: dict[str, str], **params: str) -> httpx2.Response:
        return self.hub.client.get(path, headers=headers, params=params)


def ok(response: httpx2.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def two_projects(tmp_path: Path) -> TwoProjects:
    labels = ("winter", "blizzard")
    sources = {f"{label}-issues": FakeWorkSource(name=f"{label}-issues", title=f"{label} issue") for label in labels}
    hub = build_hub(
        tmp_path,
        auth_mode=AUTH_MODE_OAUTH,
        work_sources=sources,
        link=False,
        repositories=[
            RepositorySeed(FIXTURE_FORGE_URL, label, f"{label}-code", "main", FIXTURE_FORGE_SECRET) for label in labels
        ],
    )
    client = hub.client
    admin = _signed_in(hub, "root", Role.SUPERUSER)
    seed_fake_work_sources(hub.engine, sources, tmp_path=tmp_path, link=False)
    ids = {"winter": default_project(hub.engine), "blizzard": str(seed_project(hub.engine, "blizzard"))}
    seed_runner(hub, RUNNER_ID, name=RUNNER_NAME, projects=(ids["winter"],))
    icon = {"media_type": "image/png", "data": base64.b64encode(_PNG).decode()}
    urgency = ok(client.post("/api/urgencies", json={"slug": "now", "icon": icon}, headers=admin), 201)
    choices = {"pass": {"description": "ok", "to": "done"}}
    node = {"executor": "runner", "prompt": "work", "judgement": {"prompt": "judge", "choices": choices}}
    marked = json.dumps({"name": "marked", "entry": "build", "icon": icon, "nodes": {"build": node}})
    graph = ok(client.post("/api/graphs", json={"definition_yaml": marked}, headers=admin), 201)["graph_id"]

    rows = {label: _project(hub, admin, label, ids[label]) for label in labels}
    crossing = _fleet_item(hub, "winter item from afar", rows["winter"], author_chunk=rows["blizzard"].chunk)
    repository = ok(client.get(f"/api/repositories/{rows['winter'].repository}", headers=admin))
    credentials = ok(client.get("/api/credentials", headers=admin))["credentials"]
    guest_role = builtin_role(hub, Role.GUEST)
    return TwoProjects(
        hub,
        admin,
        seed_member_with(hub, "visitor", {ids["winter"]: guest_role}),
        seed_member_with(hub, "everywhere", {None: guest_role}),
        rows["winter"],
        rows["blizzard"],
        crossing,
        graph,
        urgency["urgency_id"],
        urgency["icon"]["digest"],
        frozenset(
            {RUNNER_ID, RUNNER_NAME, FIXTURE_FORGE_SECRET, repository["forge_id"], repository["forge_slug"]}
            | {credential[key] for credential in credentials for key in ("credential_id", "slug")}
        ),
    )


def submitted(world: TwoProjects) -> TwoProjects:
    """``world`` with each project's chunk submitted to the flow of its own project's repository."""
    connections = hub_store_connections(world.hub.engine)
    at = world.hub.clock.now()

    def submit(rows: ProjectRows) -> ProjectRows:
        with chunk_unit(connections, rows.chunk) as unit:
            held = FlowStore(connections, world.hub.clock).submit(
                rows.chunk,
                node_id="nd_deliver",
                epoch=1,
                generation=0,
                resources=[FlowResource(rows.repository, "main")],
                at=at,
                transaction=unit,
            )
        assert held is not None
        [flow] = held.flows
        ids = {held.submission_id, flow.flow_id}
        return replace(rows, submission=held.submission_id, flow=flow.flow_id, markers=rows.markers | ids)

    return replace(world, winter=submit(world.winter), blizzard=submit(world.blizzard))


def _signed_in(hub: HubHarness, username: str, role: Role) -> dict[str, str]:
    return {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username=username, role=role))}"}


def _project(hub: HubHarness, admin: dict[str, str], label: str, project: str) -> ProjectRows:
    client = hub.client
    ok(client.patch(f"/api/projects/{project}", json={"slug": label, "name": f"The {label} fleet"}, headers=admin))
    source, repository = f"{label}-issues", f"{label}-{label}-code"
    link_project(hub.engine, project=project, source=source, repository=repository)
    for owner in (f"repositories/{repository}", f"projects/{label}", f"projects/{label}/repository-links/{repository}"):
        check = {"slug": f"{label}-check", "command": f"make {label}"}
        ok(client.post(f"/api/{owner}/checks", headers={**admin, "If-Match": "0"}, json=check), 201)
    ingested = {"tokens": [f"{source}:1"], "project": project}
    chunk = ok(client.post("/api/chunks", json=ingested, headers=admin), 201)["chunk_id"]
    filed = {"title": f"{label} item", "body": f"about {label}"}
    item = ok(client.post("/api/work-sources/hub/items", params={"project": project}, json=filed, headers=admin), 201)
    repository_id = ok(client.get(f"/api/repositories/{repository}", headers=admin))["repository_id"]
    rows = ProjectRows(
        project,
        label,
        source,
        repository_id,
        chunk,
        item["ref"],
        item["chunk_id"],
        fleet_item="",
        markers=frozenset({project, label, repository_id, chunk, item["chunk_id"]}),
    )
    fleet_item = _fleet_item(hub, f"{label} item from the fleet", rows, author_chunk=chunk)
    return replace(rows, fleet_item=fleet_item, markers=rows.markers | {f"ch_{fleet_item}"})


def _fleet_item(hub: HubHarness, title: str, rows: ProjectRows, *, author_chunk: str) -> str:
    """The ref of an item in ``rows``' project the fleet filed from ``author_chunk``."""
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(rows.chunk)
    assert chunk is not None
    author = WorkItemAuthor.fleet(runner_id=RUNNER_ID, chunk_id=author_chunk, node_name="build")
    return seed_work_item(
        scoped_connections(hub.engine, hub.tenant),
        graph_id=chunk.graph_id,
        title=title,
        author=author,
        at=hub.clock.now(),
        project_id=ProjectId(rows.project),
    ).ref
