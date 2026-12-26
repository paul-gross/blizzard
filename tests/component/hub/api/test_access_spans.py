"""What the access check decided, on the request's span: the verb and whether it was allowed, for an allowed request, a
``403`` and a record hidden from the caller, whoever words the refusal; and never the person."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.util.types import AttributeValue
from sqlalchemy import insert

from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import (
    FakeWorkSource,
    HubHarness,
    build_hub,
    default_project,
    link_project,
    seed_fake_work_sources,
    seed_hub_admin,
    seed_project,
    seed_runner_in,
    seed_session,
    seed_user,
    stamp,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing, build_platform_tracing
from winter_fleet.foundation.tenants import TENANT_HEADER
from winter_fleet.foundation.trace_export.config import TracingConfig
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.operations.queue import FoldWaitsOnUnseen, GroupService
from winter_fleet.hub.store import schema

_CALLER = "blizzard.caller"
_VERB = "blizzard.verb"
_ALLOWED = "blizzard.allowed"
_AUTOMATION_IDENTITY = "blizzard.automation_identity"

type Send = Callable[[], httpx2.Response]


@dataclass(frozen=True)
class World:
    """Two projects, ``alpha`` drawing from source ``a`` and ``beta`` from ``b``, in a hub whose spans are kept."""

    hub: HubHarness
    admin: dict[str, str]
    alpha: str
    beta: str
    tracing: IPlatformTracing
    exporter: InMemorySpanExporter

    def ingest(self, token: str, project: str) -> str:
        body = {"tokens": [token], "project": project}
        return _ok(self.hub.client.post("/api/chunks", json=body, headers=self.admin), 201)["chunk_id"]

    def contributor(self) -> dict[str, str]:
        return seed_member_with(self.hub, "dev", {self.alpha: builtin_role(self.hub, Role.CONTRIBUTOR)})

    def server_spans(self) -> list[ReadableSpan]:
        """Every request's span so far, oldest first; the hub records none after this."""
        self.tracing.shutdown(5.0)
        served = [span for span in self.exporter.get_finished_spans() if span.kind.name == "SERVER"]
        return sorted(served, key=lambda span: span.start_time or 0)

    def last(self) -> dict[str, AttributeValue]:
        """The newest request's span attributes."""
        return dict(self.server_spans()[-1].attributes or {})


@pytest.fixture
def world(tmp_path: Path) -> World:
    exporter = InMemorySpanExporter()
    tracing = build_platform_tracing(
        TracingConfig(platform=True, platform_sample_ratio=1.0),
        {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"},
        resource={"service.name": "hub-test"},
        scope="blizzard.hub.platform",
        scope_version="1",
        exporter=exporter,
    )
    hub = build_hub(
        tmp_path,
        auth_mode=AUTH_MODE_OAUTH,
        work_sources={name: FakeWorkSource(name=name) for name in ("a", "b")},
        link=False,
        platform_tracing=tracing,
    )
    seed_fake_work_sources(hub.engine, ("a", "b"), tmp_path=tmp_path, link=False)
    alpha, beta = default_project(hub.engine), seed_project(hub.engine, "beta")
    link_project(hub.engine, project=alpha, source="a")
    link_project(hub.engine, project=beta, source="b")
    admin = {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username='root', role=Role.SUPERUSER))}"}
    return World(hub, admin, alpha, beta, tracing, exporter)


def _ok(response: httpx2.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _decided(attributes: dict[str, AttributeValue]) -> tuple[AttributeValue | None, AttributeValue | None]:
    return attributes.get(_VERB), attributes.get(_ALLOWED)


def test_an_allowed_request_a_403_and_a_hidden_record_each_carry_the_verb_and_the_decision(world: World) -> None:
    mine, theirs = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    member = world.contributor()
    client = world.hub.client

    _ok(client.get(f"/api/chunks/{mine}", headers=member))
    _ok(client.post("/api/hosts", json={"name": "box"}, headers=member), 403)
    _ok(client.get(f"/api/chunks/{theirs}", headers=member), 404)
    _ok(client.get("/api/chunks/chk_doesnotexist", headers=member), 404)

    allowed, refused, hidden, missing = [dict(span.attributes or {}) for span in world.server_spans()[-4:]]
    assert _decided(allowed) == ("fleet:view", True)
    assert _decided(refused) == ("runner:add", False)
    assert _decided(hidden) == ("fleet:view", False)
    assert _decided(missing) == ("fleet:view", True)
    for attributes in (allowed, refused, hidden, missing):
        assert attributes[_CALLER] == "operator"
        assert _AUTOMATION_IDENTITY not in attributes


@pytest.mark.parametrize(
    "path",
    [
        "/api/projects/{project}",
        "/api/projects/{project}/checks",
        "/api/projects/{project}/source-links",
        "/api/repositories/{repository}",
        "/api/repositories/{repository}/checks",
        "/api/projects/default/repository-links/{repository}/checks",
        "/api/work-sources/{source}",
        "/api/work-sources/{source}/items",
        "/api/work-sources/{source}/items/1",
        "/api/work-sources/hub/items/{item}",
        "/api/chunks/{chunk}/work-items",
    ],
)
def test_a_view_of_a_hidden_record_is_recorded_refused_and_of_a_missing_one_allowed(world: World, path: str) -> None:
    client = world.hub.client
    link_project(world.hub.engine, project=world.beta, repository="acme-widget")
    filed = {"title": "t", "body": "b"}
    item = client.post("/api/work-sources/hub/items", params={"project": world.beta}, json=filed, headers=world.admin)
    names = {
        "project": "beta",
        "repository": "acme-widget",
        "source": "b",
        "item": _ok(item, 201)["ref"],
        "chunk": world.ingest("b:1", world.beta),
    }
    member = world.contributor()

    _ok(client.get(path.format(**names), headers=member), 404)
    _ok(client.get(path.format(**dict.fromkeys(names, "777")), headers=member), 404)

    hidden, missing = [dict(span.attributes or {}) for span in world.server_spans()[-2:]]
    assert _decided(hidden) == ("fleet:view", False)
    assert _decided(missing) == ("fleet:view", True)


def test_no_span_attribute_names_the_person(world: World) -> None:
    mine, theirs = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    role = builtin_role(world.hub, Role.CONTRIBUTOR)
    member = seed_member_with(world.hub, "zebedee-quill", {world.alpha: role})
    client = world.hub.client
    user_id = _ok(client.get("/api/me", headers=member))["user_id"]

    _ok(client.get(f"/api/chunks/{mine}", headers=member))
    _ok(client.post("/api/hosts", json={"name": "box"}, headers=member), 403)
    _ok(client.get(f"/api/chunks/{theirs}", headers=member), 404)

    world.server_spans()
    held = repr([dict(span.attributes or {}) for span in world.exporter.get_finished_spans()])
    assert user_id not in held
    assert "zebedee-quill" not in held


def _hidden_prerequisite(world: World) -> Send:
    mine, theirs = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    member, body = world.contributor(), {"prerequisite_chunk_id": theirs}
    return lambda: world.hub.client.post(f"/api/chunks/{mine}/dependencies", json=body, headers=member)


def _hidden_wait_released(world: World) -> Send:
    mine, theirs = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    member, body = world.contributor(), {"prerequisite_chunk_id": theirs}
    return lambda: world.hub.client.post(f"/api/chunks/{mine}/dependencies/release", json=body, headers=member)


def _hidden_batch_member(world: World) -> Send:
    mine, theirs = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    member, body = world.contributor(), {"merge_chunk_ids": [theirs]}
    return lambda: world.hub.client.post(f"/api/chunks/{mine}/group", json=body, headers=member)


def _hidden_query_project(world: World) -> Send:
    member = world.contributor()
    return lambda: world.hub.client.get("/api/chunks", params={"project": "beta"}, headers=member)


def _hidden_stream_project(world: World) -> Send:
    member = world.contributor()
    return lambda: world.hub.client.get("/api/events/stream", params={"project": "beta"}, headers=member)


def _hidden_body_project(world: World) -> Send:
    member, body = world.contributor(), {"tokens": ["a:1"], "project": "beta"}
    return lambda: world.hub.client.post("/api/chunks", json=body, headers=member)


def _hidden_hub_item(world: World) -> Send:
    item, client = {"title": "t", "body": "b"}, world.hub.client
    created = client.post("/api/work-sources/hub/items", params={"project": world.beta}, json=item, headers=world.admin)
    member, body = world.contributor(), {"tokens": [f"hub:{_ok(created, 201)['ref']}"]}
    return lambda: client.post("/api/chunks", json=body, headers=member)


def _gone_prerequisite(world: World) -> Send:
    mine, gone = world.ingest("a:1", world.alpha), world.ingest("b:1", world.beta)
    deleted = world.hub.client.request("DELETE", f"/api/chunks/{gone}", json={}, headers=world.admin)
    assert deleted.is_success, deleted.text
    member, body = world.contributor(), {"prerequisite_chunk_id": gone}
    return lambda: world.hub.client.post(f"/api/chunks/{mine}/dependencies", json=body, headers=member)


def _flow_no_reached_project_links(world: World) -> Send:
    flow = stamp(
        schema.flows,
        flow_id="flw_x",
        resource="repo:rp_x/main",
        repository_id="rp_x",
        branch="main",
        created_at=world.hub.clock.now(),
    )
    with world.hub.engine.begin() as conn:
        conn.execute(insert(schema.flows).values(flow))
    member = world.contributor()
    return lambda: world.hub.client.get("/api/flows/flw_x", headers=member)


_PROMOTING = {"chores": [{"key": "arch", "routine": "arch", "promote": True}]}


def _promoting_cadence(world: World) -> Send:
    editor = seed_member_with(world.hub, "editor", {world.alpha: seed_role(world.hub, [Permission.CADENCE_EDIT])})
    body = {"slug": "nightly", "spacing": "1d", **_PROMOTING}
    return lambda: world.hub.client.post(f"/api/projects/{world.alpha}/cadences", json=body, headers=editor)


def _promoting_cadence_applied(world: World) -> Send:
    editor = seed_member_with(
        world.hub, "editor", {None: seed_role(world.hub, [Permission.FLEET_VIEW, Permission.CADENCE_EDIT])}
    )
    cadence = {"slug": "nightly", "name": "nightly", "project": "default", "spacing": "1d", **_PROMOTING}
    body = {"version": 3, "cadences": [cadence]}
    return lambda: world.hub.client.post("/api/config/apply", json=body, headers=editor)


def _hidden_name_applied(world: World, project: dict[str, object], **sections: object) -> Send:
    viewer = seed_member_with(world.hub, "viewer", {world.alpha: seed_role(world.hub, [Permission.FLEET_VIEW])})
    body = {"version": 3, "projects": [{"slug": "default", **project}], **sections}
    return lambda: world.hub.client.post("/api/config/apply", json=body, headers=viewer)


def _hidden_source_applied(world: World) -> Send:
    return _hidden_name_applied(world, {"sources": ["b"]})


def _hidden_project_applied(world: World) -> Send:
    scope = {"slug": "docs", "description": "Docs", "project": world.beta}
    return _hidden_name_applied(world, {}, scopes=[scope])


@pytest.mark.parametrize(
    ("arrange", "status", "verb"),
    [
        (_hidden_source_applied, 422, Permission.FLEET_VIEW),
        (_hidden_project_applied, 422, Permission.FLEET_VIEW),
        (_hidden_prerequisite, 404, Permission.FLEET_VIEW),
        (_hidden_wait_released, 409, Permission.CHUNK_CONTROL),
        (_hidden_batch_member, 404, Permission.CHUNK_CONTROL),
        (_hidden_query_project, 422, Permission.FLEET_VIEW),
        (_hidden_stream_project, 422, Permission.FLEET_VIEW),
        (_hidden_body_project, 422, Permission.CHUNK_INGEST),
        (_hidden_hub_item, 422, Permission.CHUNK_INGEST),
        (_gone_prerequisite, 404, Permission.FLEET_VIEW),
        (_flow_no_reached_project_links, 404, Permission.FLEET_VIEW),
        (_promoting_cadence, 403, Permission.CHUNK_CONTROL),
        (_promoting_cadence_applied, 403, Permission.CHUNK_CONTROL),
    ],
)
def test_a_refusal_the_route_words_itself_replaces_the_gates_allowance(
    world: World, arrange: Callable[[World], Send], status: int, verb: Permission
) -> None:
    _ok(arrange(world)(), status)

    assert _decided(world.last()) == (str(verb), False)


def test_a_fold_that_comes_to_wait_on_an_unseen_chunk_is_recorded_as_hidden(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    survivor, folded = world.ingest("a:1", world.alpha), world.ingest("a:2", world.alpha)
    member = world.contributor()

    def waits_on_unseen(*_: object, **__: object) -> None:
        raise FoldWaitsOnUnseen(folded)

    monkeypatch.setattr(GroupService, "group", waits_on_unseen)
    body = {"merge_chunk_ids": [folded]}
    _ok(world.hub.client.post(f"/api/chunks/{survivor}/group", json=body, headers=member), 404)

    assert _decided(world.last()) == ("fleet:view", False)


def test_a_second_verb_that_is_allowed_leaves_the_gates_verb(world: World) -> None:
    waiting, first = world.ingest("a:1", world.alpha), world.ingest("a:2", world.alpha)
    member, body = world.contributor(), {"prerequisite_chunk_id": first}

    _ok(world.hub.client.post(f"/api/chunks/{waiting}/dependencies", json=body, headers=member), 202)

    assert _decided(world.last()) == ("chunk:control", True)


def test_a_hub_administrator_admitted_beside_the_verb_carries_the_gates_verb(world: World) -> None:
    other = world.hub.add_tenant("other")
    root = seed_user(world.hub, username="hubroot", role=Role.PENDING)
    seed_hub_admin(world.hub.engine, root.user_id)
    headers = {"Cookie": f"bz_session={seed_session(world.hub, root)}", TENANT_HEADER: other.tenant}

    _ok(world.hub.client.get("/api/invitations", headers=headers))

    assert _decided(world.last()) == ("user:manage", True)


def test_a_runners_own_request_carries_its_caller_and_no_decision(world: World) -> None:
    token = seed_runner_in(world.hub.process, world.hub.tenant, "rn_01JRUNNERA", name="runner-a", workspace_id="w")

    _ok(world.hub.client.get("/api/fleet/queue/peek", headers={"Authorization": f"Bearer {token}"}))

    attributes = world.last()
    assert attributes[_CALLER] == "runner"
    assert _decided(attributes) == (None, None)
