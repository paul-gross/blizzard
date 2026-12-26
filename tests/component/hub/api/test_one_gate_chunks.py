"""The one gate over the chunk, queue, and attention routes: a member granted in one project acts on its chunks, finds
another project's answering exactly as an unknown chunk, and is refused an act they lack naming the verb and their
project; a role holding only named verbs gets exactly those acts; a chunk cannot wait on one its caller cannot see;
listings narrow to the projects their verb counts in; and a built-in role answers a missing chunk as it did before."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.support.gate_decisions import GATE_YAML
from tests.support.reach_seeds import builtin_role, seed_member_with, seed_role
from tests.support.scaffolding import (
    FakeWorkSource,
    HubHarness,
    build_hub,
    default_project,
    link_project,
    seed_fake_work_sources,
    seed_project,
    seed_runner,
    seed_session,
    seed_user,
)
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.wire.auth import PERMISSION_REQUIRED

_UNKNOWN = "chk_doesnotexist"


@dataclass(frozen=True)
class World:
    hub: HubHarness
    admin: dict[str, str]
    alpha: str
    beta: str
    alpha_slug: str


@pytest.fixture
def world(tmp_path: Path) -> World:
    """Two projects — ``alpha`` (the tenant's first) drawing from source ``a``, ``beta`` from ``b`` — and a
    superuser to seed through."""
    hub = build_hub(
        tmp_path, auth_mode=AUTH_MODE_OAUTH, work_sources={n: FakeWorkSource(name=n) for n in ("a", "b")}, link=False
    )
    seed_fake_work_sources(hub.engine, ("a", "b"), tmp_path=tmp_path, link=False)
    alpha = default_project(hub.engine)
    beta = seed_project(hub.engine, "beta")
    link_project(hub.engine, project=alpha, source="a")
    link_project(hub.engine, project=beta, source="b")
    admin = {"Cookie": f"bz_session={seed_session(hub, seed_user(hub, username='root', role=Role.SUPERUSER))}"}
    slug = _ok(hub.client.get(f"/api/projects/{alpha}", headers=admin))["slug"]
    return World(hub, admin, alpha, beta, slug)


def _ok(response: httpx2.Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _ingest(world: World, token: str, project: str, *, promote: bool = False) -> str:
    body = {"tokens": [token], "project": project}
    chunk_id = _ok(world.hub.client.post("/api/chunks", json=body, headers=world.admin), 201)["chunk_id"]
    if promote:
        _ok(world.hub.client.post(f"/api/chunks/{chunk_id}/promote", headers=world.admin), 202)
    return chunk_id


def _refused(response: httpx2.Response, verb: Permission, area: str) -> None:
    body = _ok(response, 403)
    assert body["type"] == PERMISSION_REQUIRED
    assert (body["verb"], body["area"], body["detail"]) == (str(verb), area, f"needs {verb} in {area}")


def _as_unknown(hidden: httpx2.Response, unknown: httpx2.Response, hidden_id: str) -> None:
    """``hidden`` answers exactly as ``unknown`` does, the id it names aside."""
    assert (hidden.status_code, unknown.status_code) == (404, 404), (hidden.text, unknown.text)
    assert hidden.json() == {
        key: value.replace(_UNKNOWN, hidden_id) if isinstance(value, str) else value
        for key, value in unknown.json().items()
    }


def test_a_project_contributor_acts_there_and_finds_another_projects_chunk_unknown(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    client = world.hub.client

    assert _ok(client.get(f"/api/chunks/{mine}", headers=member))["chunk_id"] == mine
    _ok(client.post(f"/api/chunks/{mine}/pause", json={}, headers=member), 202)
    _as_unknown(
        client.get(f"/api/chunks/{theirs}", headers=member),
        client.get(f"/api/chunks/{_UNKNOWN}", headers=member),
        theirs,
    )
    _as_unknown(
        client.post(f"/api/chunks/{theirs}/pause", json={}, headers=member),
        client.post(f"/api/chunks/{_UNKNOWN}/pause", json={}, headers=member),
        theirs,
    )


def test_a_project_viewer_is_refused_control_naming_the_verb_and_the_project(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    viewer = seed_member_with(world.hub, "viewer", {world.alpha: builtin_role(world.hub, Role.GUEST)})
    # chunk:control is held somewhere, so the refusal names the project rather than answering before the read.
    both = seed_member_with(
        world.hub,
        "both",
        {world.alpha: builtin_role(world.hub, Role.GUEST), world.beta: builtin_role(world.hub, Role.CONTRIBUTOR)},
    )

    _refused(
        world.hub.client.post(f"/api/chunks/{mine}/pause", json={}, headers=both),
        Permission.CHUNK_CONTROL,
        world.alpha_slug,
    )
    _refused(
        world.hub.client.post(f"/api/chunks/{mine}/pause", json={}, headers=viewer), Permission.CHUNK_CONTROL, "project"
    )


def test_a_role_of_named_verbs_gets_exactly_those_acts(world: World) -> None:
    ready = [_ingest(world, f"a:{n}", world.alpha, promote=True) for n in (1, 2)]
    member = seed_member_with(
        world.hub,
        "narrow",
        {world.alpha: seed_role(world.hub, [Permission.FLEET_VIEW, Permission.CHUNK_INGEST, Permission.QUEUE_REORDER])},
    )
    client = world.hub.client
    # chunk:control counts nowhere for this role, so each control act is refused before its chunk is read.

    ingested = _ok(client.post("/api/chunks", json={"tokens": ["a:9"]}, headers=member), 201)["chunk_id"]
    _refused(client.post(f"/api/chunks/{ingested}/promote", headers=member), Permission.CHUNK_CONTROL, "project")
    _ok(client.post("/api/queue/placement", json=_front(ready[1]), headers=member))
    _refused(
        client.post(f"/api/chunks/{ready[0]}/group", json={"merge_chunk_ids": [ready[1]]}, headers=member),
        Permission.CHUNK_CONTROL,
        "project",
    )
    _refused(
        client.post(f"/api/chunks/{ready[0]}/pause", json={}, headers=member),
        Permission.CHUNK_CONTROL,
        "project",
    )


def _front(chunk_id: str) -> dict[str, object]:
    return {"chunk_id": chunk_id, "placement": {"kind": "front"}}


def test_an_ingest_into_a_project_the_caller_does_not_reach_answers_as_an_unknown_project(world: World) -> None:
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})

    client = world.hub.client

    hidden = client.post("/api/chunks", json={"tokens": ["b:1"], "project": "beta"}, headers=member)
    unknown = client.post("/api/chunks", json={"tokens": ["b:1"], "project": "nope"}, headers=member)

    assert (hidden.status_code, unknown.status_code) == (422, 422), (hidden.text, unknown.text)
    assert hidden.text.replace("beta", "nope") == unknown.text
    # Nothing the tokens hold reveals the hidden project either: the call acts in the only project the caller sees.
    chosen = client.post("/api/chunks", json={"tokens": ["b:1"]}, headers=member)
    assert chosen.status_code == 422, chosen.text
    assert world.beta not in chosen.text and "beta" not in chosen.text.replace('"b"', "")


@pytest.mark.parametrize("ready", [True, False])
def test_project_reorders_and_list_entries_keep_other_slots(world: World, ready: bool) -> None:
    path = "/api/queue" if ready else "/api/backlog"
    action = "promote" if ready else "demote"
    client = world.hub.client
    dev = builtin_role(world.hub, Role.CONTRIBUTOR)
    member = seed_member_with(world.hub, "dev", {world.alpha: dev})
    reader = seed_member_with(world.hub, "both", {world.alpha: dev, world.beta: builtin_role(world.hub, Role.GUEST)})
    first = _ingest(world, "b:1", world.beta, promote=ready)
    a = _ingest(world, "a:1", world.alpha, promote=ready)
    middle = _ingest(world, "b:2", world.beta, promote=ready)
    b = _ingest(world, "a:2", world.alpha, promote=ready)
    entering = _ingest(world, "a:3", world.alpha, promote=not ready)
    transition = f"/api/chunks/{entering}/{action}"
    initial = [first, a, middle, b]
    rows = _ok(client.put(path, json={"chunk_ids": initial}, headers=world.admin))["entries"]
    assert [row["chunk_id"] for row in rows] == initial
    for headers, status in ((member, 409), (reader, 403)):
        for response, verb in (
            (client.put(path, json={"chunk_ids": [first]}, headers=headers), Permission.QUEUE_REORDER),
            (
                client.post(path + "/position", json={"chunk_id": b, "after_chunk_id": first}, headers=headers),
                Permission.QUEUE_REORDER,
            ),
            (client.post(transition, json={"after_chunk_id": first}, headers=headers), Permission.CHUNK_CONTROL),
        ):
            if status == 403:
                _refused(response, verb, "beta")
            else:
                assert (
                    _ok(response, 409)["type"]
                    == _ok(client.post(path + "/placement", json=_front(_UNKNOWN), headers=headers), 409)["type"]
                )
    for response, expected in (
        (client.put(path, json={"chunk_ids": [b]}, headers=member), [b, a]),
        (client.post(path + "/position", json={"chunk_id": a, "after_chunk_id": None}, headers=member), [a, b]),
        (client.post(path + "/placement", json=_front(b), headers=member), [b, a]),
    ):
        rows = _ok(response)["entries"]
        assert [(row["position"], row["chunk_id"]) for row in rows] == list(enumerate(expected))
    _ok(client.post(transition, json={"to_top": True}, headers=member), 202)
    rows = _ok(client.get(path, headers=world.admin))["entries"]
    assert [row["chunk_id"] for row in rows] == [first, entering, middle, b, a]


def test_a_reorder_naming_a_hidden_chunk_answers_as_one_the_list_does_not_hold(world: World) -> None:
    theirs = _ingest(world, "b:1", world.beta, promote=True)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    client = world.hub.client

    hidden = client.post("/api/queue/placement", json=_front(theirs), headers=member)
    unknown = client.post("/api/queue/placement", json=_front(_UNKNOWN), headers=member)

    assert (hidden.status_code, unknown.status_code) == (409, 409)
    assert hidden.json()["type"] == unknown.json()["type"]
    assert hidden.json()["detail"] == unknown.json()["detail"].replace(_UNKNOWN, theirs)


def test_a_chunk_cannot_wait_on_one_its_caller_cannot_see(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    client = world.hub.client

    hidden = client.post(f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": theirs}, headers=member)
    unknown = client.post(f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": _UNKNOWN}, headers=member)

    _as_unknown(hidden, unknown, theirs)


def test_listings_narrow_to_the_projects_their_verb_counts_in(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha, promote=True)
    theirs = _ingest(world, "b:1", world.beta, promote=True)
    mine_backlog = _ingest(world, "a:2", world.alpha)
    _ingest(world, "b:2", world.beta)
    member = seed_member_with(world.hub, "viewer", {world.alpha: builtin_role(world.hub, Role.GUEST)})
    client = world.hub.client

    listed = _ok(client.get("/api/chunks", headers=member))["chunks"]
    assert {c["chunk_id"] for c in listed} == {mine, mine_backlog}
    assert _ok(client.get("/api/chunk-counts", headers=member))["total"] == 2
    assert [e["chunk_id"] for e in _ok(client.get("/api/queue", headers=member))["entries"]] == [mine]
    assert [e["chunk_id"] for e in _ok(client.get("/api/backlog", headers=member))["entries"]] == [mine_backlog]
    bulk = _ok(client.get("/api/work-items", params={"chunk_id": [mine, theirs]}, headers=member))["chunks"]
    assert set(bulk) == {mine}
    # A tenant-wide viewer still reads every project's.
    assert len(_ok(client.get("/api/chunks", headers=world.admin))["chunks"]) == 4
    assert _ok(client.get("/api/chunk-counts", headers=world.admin))["total"] == 4


def _claim(world: World, chunk_id: str, runner_id: str) -> None:
    _ok(world.hub.client.post(f"/api/chunks/{chunk_id}/promote", headers=world.admin), 202)
    claim = {"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["e"]}
    _ok(world.hub.client.post("/api/fleet/routes", json=claim), 201)


def _ask(world: World, token: str, project: str, runner_id: str) -> str:
    chunk_id = _ingest(world, token, project)
    _claim(world, chunk_id, runner_id)
    question_id = f"qn_{project}"
    asked = {
        "question_id": question_id,
        "chunk_id": chunk_id,
        "node_id": "nd_build",
        "session_id": f"sess-{question_id}",
        "runner_id": runner_id,
        "epoch": 1,
        "question": "Which API?",
        "options": ["rest", "graphql"],
        "asked_at": "2026-08-12T09:00:00+00:00",
    }
    _ok(world.hub.client.post("/api/questions", json=asked, headers=world.admin), 201)
    return question_id


def _park_at_gate(world: World, token: str, project: str, runner_id: str, build_node_id: str) -> str:
    chunk_id = _ingest(world, token, project)
    _claim(world, chunk_id, runner_id)
    lease = {
        "runner_id": runner_id,
        "facts": [{"seq": 1, "kind": "lease.minted", "payload": {"chunk_id": chunk_id, "epoch": 1}}],
    }
    _ok(world.hub.client.post("/api/fleet/events", json=lease))
    completion: dict[str, object] = {
        "choice": "pass",
        "epoch": 1,
        "runner_id": runner_id,
        "from_node_id": build_node_id,
        "artifacts": [],
    }
    parked = _ok(world.hub.client.post(f"/api/fleet/chunks/{chunk_id}/completions", json=completion))
    assert parked["outcome"] == "parked_at_gate", parked
    decision = _ok(world.hub.client.get(f"/api/chunks/{chunk_id}", headers=world.admin))["decision"]
    return str(decision["decision_id"])


def test_attention_listings_narrow_to_the_projects_their_verb_counts_in(world: World) -> None:
    graph = _ok(world.hub.client.post("/api/graphs", json={"definition_yaml": GATE_YAML}, headers=world.admin), 201)
    build = next(n["node_id"] for n in graph["nodes"] if n["name"] == "build")
    seed_runner(world.hub, "r-a", projects=(world.alpha,))
    seed_runner(world.hub, "r-b", projects=(world.beta,))
    mine_q = _ask(world, "a:1", world.alpha, "r-a")
    theirs_q = _ask(world, "b:1", world.beta, "r-b")
    mine_d = _park_at_gate(world, "a:2", world.alpha, "r-a", build)
    theirs_d = _park_at_gate(world, "b:2", world.beta, "r-b", build)
    member = seed_member_with(world.hub, "viewer", {world.alpha: builtin_role(world.hub, Role.GUEST)})
    client = world.hub.client

    def questions(headers: dict[str, str]) -> set[str]:
        return {q["question_id"] for q in _ok(client.get("/api/questions", headers=headers))}

    def decisions(headers: dict[str, str]) -> set[str]:
        return {d["decision_id"] for d in _ok(client.get("/api/decisions", headers=headers))["decisions"]}

    assert questions(member) == {mine_q}
    assert questions(world.admin) == {mine_q, theirs_q}
    assert decisions(member) == {mine_d}
    assert decisions(world.admin) == {mine_d, theirs_d}


def test_a_listing_narrowed_to_a_hidden_project_answers_as_an_unknown_one(world: World) -> None:
    member = seed_member_with(world.hub, "viewer", {world.alpha: builtin_role(world.hub, Role.GUEST)})
    client = world.hub.client

    hidden = client.get("/api/chunks", params={"project": world.beta}, headers=member)
    unknown = client.get("/api/chunks", params={"project": "nope"}, headers=member)

    assert (hidden.status_code, unknown.status_code) == (422, 422)
    assert hidden.text.replace(world.beta, "nope") == unknown.text
    by_slug = client.get("/api/chunks", params={"project": "beta"}, headers=member)
    assert by_slug.text.replace("beta", "nope") == unknown.text


def test_built_in_tenant_roles_answer_a_missing_chunk_as_before(world: World) -> None:
    guest = _signed_in(world, "guest", Role.GUEST)
    contributor = _signed_in(world, "contributor", Role.CONTRIBUTOR)
    client = world.hub.client

    _refused(client.post(f"/api/chunks/{_UNKNOWN}/pause", json={}, headers=guest), Permission.CHUNK_CONTROL, "project")
    assert client.post(f"/api/chunks/{_UNKNOWN}/pause", json={}, headers=contributor).status_code == 404
    assert client.get(f"/api/chunks/{_UNKNOWN}", headers=guest).status_code == 404


def _signed_in(world: World, username: str, role: Role) -> dict[str, str]:
    return {"Cookie": f"bz_session={seed_session(world.hub, seed_user(world.hub, username=username, role=role))}"}


def test_a_malformed_act_on_a_hidden_chunk_answers_as_one_on_an_unknown_chunk(world: World) -> None:
    theirs = _ingest(world, "b:1", world.beta)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    client = world.hub.client

    for body in (None, {"nonsense": 1}):
        hidden = client.post(f"/api/chunks/{theirs}/pause", json=body, headers=member)
        unknown = client.post(f"/api/chunks/{_UNKNOWN}/pause", json=body, headers=member)
        assert hidden.status_code == unknown.status_code, (hidden.text, unknown.text)
        assert hidden.text.replace(theirs, _UNKNOWN) == unknown.text

    # A well-formed act on the hidden chunk still answers its unknown-chunk 404.
    valid = client.post(f"/api/chunks/{theirs}/pause", json={"reason": "x"}, headers=member)
    assert valid.status_code == 404, valid.text


def test_ingesting_a_hidden_projects_hub_item_is_refused_naming_no_project(world: World) -> None:
    client = world.hub.client
    created = client.post(
        "/api/work-sources/hub/items",
        params={"project": world.beta},
        json={"title": "t", "body": "b"},
        headers=world.admin,
    )
    assert created.status_code == 201, created.text
    ref = created.json()["ref"]
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})

    for body in ({"tokens": [f"hub:{ref}"]}, {"tokens": [f"hub:{ref}"], "project": world.alpha}):
        refused = client.post("/api/chunks", json=body, headers=member)
        assert refused.status_code == 422, refused.text
        assert refused.json()["type"] == "urn:blizzard:problem:ingest-item-project-mismatch"
        assert world.beta not in refused.text and "beta" not in refused.text


def test_a_declarer_without_view_finds_a_hidden_prerequisite_unknown(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    control_only = seed_member_with(world.hub, "ctl", {world.alpha: seed_role(world.hub, [Permission.CHUNK_CONTROL])})
    client = world.hub.client

    hidden = client.post(
        f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": theirs}, headers=control_only
    )
    unknown = client.post(
        f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": _UNKNOWN}, headers=control_only
    )

    _as_unknown(hidden, unknown, theirs)


def test_grouping_never_makes_a_chunk_wait_on_one_its_caller_cannot_see(world: World) -> None:
    folded = _ingest(world, "a:1", world.alpha)
    survivor = _ingest(world, "a:2", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    client = world.hub.client
    declared = client.post(
        f"/api/chunks/{folded}/dependencies", json={"prerequisite_chunk_id": theirs}, headers=world.admin
    )
    _ok(declared, 202)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})

    refused = client.post(f"/api/chunks/{survivor}/group", json={"merge_chunk_ids": [folded]}, headers=member)

    assert refused.status_code == 404, refused.text
    assert refused.json()["type"] == "urn:blizzard:problem:chunk-not-found"
    assert folded in refused.json()["detail"] and theirs not in refused.text
    assert _ok(client.get(f"/api/chunks/{folded}", headers=world.admin))["chunk_id"] == folded


def test_a_declarer_reaching_the_prerequisites_project_without_view_is_refused_naming_it(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    contributor, control = builtin_role(world.hub, Role.CONTRIBUTOR), seed_role(world.hub, [Permission.CHUNK_CONTROL])
    member = seed_member_with(world.hub, "ctl", {world.alpha: contributor, world.beta: control})

    refused = world.hub.client.post(
        f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": theirs}, headers=member
    )

    _refused(refused, Permission.FLEET_VIEW, "beta")


def test_releasing_a_wait_on_a_hidden_chunk_answers_as_one_on_an_unknown_chunk(world: World) -> None:
    mine = _ingest(world, "a:1", world.alpha)
    theirs = _ingest(world, "b:1", world.beta)
    client = world.hub.client
    _ok(
        client.post(f"/api/chunks/{mine}/dependencies", json={"prerequisite_chunk_id": theirs}, headers=world.admin),
        202,
    )
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})

    def release(prerequisite: str) -> httpx2.Response:
        body = {"prerequisite_chunk_id": prerequisite}
        return client.post(f"/api/chunks/{mine}/dependencies/release", json=body, headers=member)

    hidden, unknown = release(theirs), release(_UNKNOWN)

    assert (hidden.status_code, unknown.status_code) == (409, 409), (hidden.text, unknown.text)
    assert hidden.json() == {
        key: value.replace(_UNKNOWN, theirs) if isinstance(value, str) else value
        for key, value in unknown.json().items()
    }


def test_a_hidden_record_or_project_answers_as_a_missing_one_however_malformed_the_request(world: World) -> None:
    theirs = _ingest(world, "b:1", world.beta)
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    client = world.hub.client
    plain = {**member, "Content-Type": "text/plain"}

    def same(method: str, hidden_path: str, unknown_path: str, hidden_id: str, unknown_id: str, **kw: Any) -> None:
        hidden = client.request(method, hidden_path, **kw)
        unknown = client.request(method, unknown_path, **kw)
        assert hidden.status_code == unknown.status_code, (hidden.text, unknown.text)
        assert hidden.status_code == 404, hidden.text
        assert hidden.text.replace(hidden_id, unknown_id) == unknown.text

    for kw in ({"headers": member}, {"headers": plain, "content": b"{}"}, {"headers": plain, "content": b"[" * 200000}):
        same("POST", f"/api/chunks/{theirs}/pause", f"/api/chunks/{_UNKNOWN}/pause", theirs, _UNKNOWN, **kw)
    same(
        "GET",
        "/api/projects/beta/findings?limit=abc",
        "/api/projects/nope/findings?limit=abc",
        "beta",
        "nope",
        headers=member,
    )
    editor = seed_member_with(
        world.hub, "editor", {world.alpha: seed_role(world.hub, [Permission.PROJECT_EDIT, Permission.LINK_EDIT])}
    )
    same("PATCH", "/api/projects/beta", "/api/projects/nope", "beta", "nope", headers=editor, json={"zz": 1})
    same(
        "PATCH",
        "/api/projects/beta/repository-links/acme-widget",
        "/api/projects/nope/repository-links/acme-widget",
        "beta",
        "nope",
        headers=editor,
        json={"zz": 1},
    )


def test_a_hidden_hub_work_item_answers_as_a_missing_one_however_malformed_the_edit(world: World) -> None:
    client = world.hub.client
    created = client.post(
        "/api/work-sources/hub/items",
        params={"project": world.beta},
        json={"title": "t", "body": "b"},
        headers=world.admin,
    )
    ref = _ok(created, 201)["ref"]
    member = seed_member_with(world.hub, "dev", {world.alpha: builtin_role(world.hub, Role.CONTRIBUTOR)})
    plain = {**member, "Content-Type": "text/plain"}
    path = "/api/work-sources/hub/items/"

    edits: list[dict[str, Any]] = [
        {"headers": member},
        {"headers": member, "json": {"title": 5}},
        {"headers": plain, "content": b"{}"},
        {"headers": member, "json": {"title": "x"}},
    ]
    for kw in edits:
        hidden = client.request("PATCH", path + ref, **kw)
        unknown = client.request("PATCH", path + "9999", **kw)
        assert hidden.status_code == unknown.status_code == 404, (hidden.text, unknown.text)
        assert hidden.text.replace(f"hub:{ref}", "hub:9999").replace(path + ref, path + "9999") == unknown.text
    # An admin still reads a missing item's 404 as before.
    missing = client.get(path + "9999", headers=world.admin)
    assert (missing.status_code, missing.json()["detail"]) == (404, "no hub:9999 work item exists")
