"""The human-plane route-permission matrix, proven end to end (component tier):
``pending`` is refused everywhere except ``GET /api/me``; ``guest`` reads every
``FLEET_VIEW`` route and is refused every mutation; a ``contributor`` and an ``admin`` get the answer the verb a
route asked for before it moved onto its own gave them.

Proves the *dynamic* half — an actual session of each role gets the status code the
static route-classification test predicts."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.route_classes import HUMAN
from tests.support.scaffolding import HubHarness, build_hub, seed_runner, seed_session, seed_user
from winter_fleet.auth_core import Permission, Role
from winter_fleet.hub.auth.permissions import expand

_GRAPH_YAML = """
name: default-delivery
entry: build
nodes:
  build:
    executor: runner
    prompt: |
      Build the change.
    judgement:
      prompt: |
        Assess the build.
      choices:
        pass:
          description: Complete and green.
          to: done
"""


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"bz_session={token}"}


def _seed_fixture(hub: HubHarness) -> dict[str, str]:
    """One graph, one ingested (not-yet-promoted) chunk, and one registered runner —
    just enough live data for each ``FLEET_VIEW`` router's detail read to return 200
    rather than 404. The runner is added and registered straight through the hub's
    own services, bypassing HTTP entirely, since neither needs a permission of its own
    to seed."""
    admin = seed_user(hub, username="root", role=Role.SUPERUSER)
    admin_token = seed_session(hub, admin)
    graph = hub.client.post("/api/graphs", json={"definition_yaml": _GRAPH_YAML}, headers=_cookie(admin_token))
    assert graph.status_code == 201, graph.text
    chunk = hub.client.post("/api/chunks", json={"tokens": ["default:210"]}, headers=_cookie(admin_token))
    assert chunk.status_code == 201, chunk.text
    seed_runner(hub, "runner-a", workspace_id="workspace-1")
    routine = hub.client.post(
        "/api/routines",
        json={
            "slug": "matrix-routine",
            "name": "matrix-routine",
            "graph_name": "default-delivery",
            "default_scope_slug": "matrix",
            "default_model": [],
            "default_effort": None,
        },
        headers=_cookie(admin_token),
    )
    assert routine.status_code == 201, routine.text
    return {
        "graph_id": graph.json()["graph_id"],
        "chunk_id": chunk.json()["chunk_id"],
        "routine_id": routine.json()["routine_id"],
    }


def _reads(ids: dict[str, str]) -> list[tuple[str, str]]:
    """One representative read per ``FLEET_VIEW``-gated router."""
    return [
        ("GET", "/api/chunks"),
        ("GET", f"/api/chunks/{ids['chunk_id']}"),
        ("GET", f"/api/chunks/{ids['chunk_id']}/work-items"),
        ("GET", "/api/graphs"),
        ("GET", f"/api/graphs/{ids['graph_id']}"),
        ("GET", "/api/queue"),
        ("GET", "/api/backlog"),
        ("GET", "/api/traces/status"),
        ("GET", "/api/egress/status"),
        ("GET", "/api/runners"),
        ("GET", "/api/runners/runner-a"),
        ("GET", "/api/decisions"),
        ("GET", "/api/questions"),
        ("GET", "/api/spend?since=2026-01-01T00:00:00Z"),
        ("GET", "/api/subscriptions"),
        ("GET", "/api/events"),
        ("GET", "/api/activity"),
        ("GET", "/api/work-sources"),
        ("GET", f"/api/routines/{ids['routine_id']}/baselines"),
    ]


def _mutations(ids: dict[str, str]) -> list[tuple[str, str, dict[str, object]]]:
    """One representative mutation per non-``FLEET_VIEW`` permission — the request
    body is schema-valid throughout, so a denial is proven as the permission gate's
    own 403 rather than an incidental 422/404 that would happen to look the same."""
    return [
        ("POST", "/api/chunks", {"tokens": ["default:211"]}),  # CHUNK_INGEST
        ("POST", f"/api/chunks/{ids['chunk_id']}/promote", {}),  # CHUNK_CONTROL
        ("PUT", "/api/queue", {"chunk_ids": []}),  # QUEUE_REORDER
        (
            "POST",
            "/api/questions",
            {
                "question_id": "qn_matrix",
                "chunk_id": ids["chunk_id"],
                "runner_id": "runner-a",
                "epoch": 1,
                "question": "Which way?",
                "asked_at": "2026-07-13T00:00:00+00:00",
            },
        ),  # QUESTION_ANSWER
        ("POST", "/api/decisions/dc_missing/resolutions", {"choice": "approve", "resolved_by": "x"}),  # GATE_RESOLVE
        ("POST", "/api/runners", {"name": "matrix-runner"}),  # RUNNER_ADD
        ("POST", "/api/runners/runner-a/enrollments", {}),  # RUNNER_ADD
        ("POST", "/api/runners/runner-a/pause", {"by": "x"}),  # RUNNER_PAUSE
        ("POST", "/api/runners/runner-a/retire", {"by": "x"}),  # RUNNER_RETIRE
        ("POST", "/api/runners/runner-a/reinstate", {"by": "x"}),  # RUNNER_RETIRE
        ("POST", "/api/runners/runner-a/token-revocations", {"by": "x"}),  # RUNNER_RETIRE
        ("POST", "/api/graphs", {"definition_yaml": _GRAPH_YAML}),  # GRAPH_EDIT
        ("GET", "/api/users", {}),  # USER_MANAGE
        ("POST", "/api/invitations", {"email": "new@example.com", "role": "guest"}),  # USER_MANAGE
        ("GET", "/api/invitations", {}),  # USER_MANAGE
        ("POST", "/api/invitations/inv_missing/revocations", {}),  # USER_MANAGE
        ("POST", "/api/analytics/re-derive", {"limit": 1}),  # ANALYTICS_ADMIN
        (
            "POST",
            "/api/egress/backfill",
            {"since": "2026-07-13T00:00:00+00:00", "until": "2026-07-13T01:00:00+00:00"},
        ),  # ANALYTICS_ADMIN
        (
            "POST",
            "/api/egress/reset",
            {"dataset": "steps", "to": "2026-07-13T00:00:00+00:00"},
        ),  # ANALYTICS_ADMIN
        (
            "POST",
            "/api/traces/replay",
            {"since": "2026-07-13T00:00:00+00:00", "until": "2026-07-13T01:00:00+00:00"},
        ),  # ANALYTICS_ADMIN
        ("DELETE", "/api/admin/tenants/ten_matrix_missing", {}),  # TENANT_ADMIN
    ]


def _hub_level(path: str) -> bool:
    """A hub-level export or administration route, gated on a hub permission no membership role holds."""
    return path.startswith(("/api/traces/", "/api/egress/", "/api/admin/"))


def _pending_refusal(path: str) -> int:
    """A person with no membership cannot enter the tenant a tenant route serves (404); a hub-level
    route serves no tenant and refuses the missing hub permission (403)."""
    return 403 if _hub_level(path) else 404


def test_guest_reads_every_fleet_view_route_and_is_refused_every_mutation(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    ids = _seed_fixture(hub)
    guest = seed_user(hub, username="reader", role=Role.GUEST)
    token = seed_session(hub, guest)

    for method, path in _reads(ids):
        resp = hub.client.request(method, path, headers=_cookie(token))
        expected = 403 if _hub_level(path) else 200
        assert resp.status_code == expected, f"{method} {path} -> {resp.status_code}: {resp.text}"

    for method, path, body in _mutations(ids):
        resp = hub.client.request(method, path, json=None if method == "GET" else body, headers=_cookie(token))
        assert resp.status_code == 403, f"{method} {path} -> {resp.status_code}: {resp.text}"


def test_pending_is_refused_every_route_but_me(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    ids = _seed_fixture(hub)
    pending = seed_user(hub, username="newcomer", role=Role.PENDING)
    token = seed_session(hub, pending)

    me = hub.client.get("/api/me", headers=_cookie(token))
    assert me.status_code == 200, me.text
    assert (me.json()["role"], me.json()["tenants"]) == (None, [])
    assert me.json()["permissions"] == []

    for method, path in _reads(ids):
        resp = hub.client.request(method, path, headers=_cookie(token))
        assert resp.status_code == _pending_refusal(path), f"{method} {path} -> {resp.status_code}: {resp.text}"

    for method, path, body in _mutations(ids):
        resp = hub.client.request(method, path, json=None if method == "GET" else body, headers=_cookie(token))
        assert resp.status_code == _pending_refusal(path), f"{method} {path} -> {resp.status_code}: {resp.text}"


#: Each human route whose gate moved onto the verb naming its act, with the verb it asked for before. A role's
#: answer on each must be the one that earlier verb gave it.
_MOVED: dict[tuple[str, str], Permission] = {
    ("POST", "/api/scopes"): Permission.GRAPH_EDIT,
    ("PATCH", "/api/scopes/{slug}"): Permission.GRAPH_EDIT,
    ("POST", "/api/scopes/{slug}/retire"): Permission.GRAPH_EDIT,
    ("POST", "/api/scopes/{slug}/enable"): Permission.GRAPH_EDIT,
    ("POST", "/api/routines"): Permission.GRAPH_EDIT,
    ("PATCH", "/api/routines/{routine_id}"): Permission.GRAPH_EDIT,
    ("POST", "/api/routines/{routine_id}/retire"): Permission.GRAPH_EDIT,
    ("POST", "/api/routines/{routine_id}/enable"): Permission.GRAPH_EDIT,
    ("PUT", "/api/routines/{routine_id}/scopes/{scope_slug}"): Permission.GRAPH_EDIT,
    ("DELETE", "/api/routines/{routine_id}/scopes/{scope_slug}"): Permission.GRAPH_EDIT,
    ("POST", "/api/projects/{project}/cadences"): Permission.GRAPH_EDIT,
    ("PATCH", "/api/cadences/{cadence_id}"): Permission.GRAPH_EDIT,
    ("POST", "/api/cadences/{cadence_id}/retire"): Permission.GRAPH_EDIT,
    ("POST", "/api/cadences/{cadence_id}/enable"): Permission.GRAPH_EDIT,
    ("POST", "/api/garden-proposals/{proposal_id}/pass"): Permission.CHUNK_CONTROL,
    ("POST", "/api/garden-proposals/{proposal_id}/accept"): Permission.CHUNK_CONTROL,
    ("POST", "/api/garden-proposals"): Permission.CHUNK_CONTROL,
    ("PATCH", "/api/garden-proposals/{proposal_id}"): Permission.CHUNK_CONTROL,
    ("POST", "/api/garden-proposals/{proposal_id}/attach"): Permission.CHUNK_CONTROL,
    ("POST", "/api/garden-proposals/{proposal_id}/detach"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/resolve"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/confirm-gone"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/wont-fix"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/not-a-finding"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/supersede"): Permission.CHUNK_CONTROL,
    ("POST", "/api/findings/reopen"): Permission.CHUNK_CONTROL,
    ("GET", "/api/backlog"): Permission.QUEUE_REORDER,
    ("POST", "/api/chunks/{chunk_id}/group"): Permission.QUEUE_REORDER,
    ("POST", "/api/hosts"): Permission.RUNNER_RETIRE,
    ("POST", "/api/hosts/{host_id}/adoptions"): Permission.RUNNER_RETIRE,
    ("POST", "/api/hosts/{host_id}/move"): Permission.RUNNER_RETIRE,
    ("POST", "/api/hosts/{host_id}/releases"): Permission.RUNNER_RETIRE,
    ("POST", "/api/hosts/{host_id}/enrollments"): Permission.RUNNER_RETIRE,
    ("POST", "/api/projects/{project}/checks"): Permission.CONFIG_EDIT,
    ("PUT", "/api/projects/{project}/checks/{slug}"): Permission.CONFIG_EDIT,
    ("DELETE", "/api/projects/{project}/checks/{slug}"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects/{project}/repository-links/{repository}/checks"): Permission.CONFIG_EDIT,
    ("PUT", "/api/projects/{project}/repository-links/{repository}/checks/{slug}"): Permission.CONFIG_EDIT,
    ("DELETE", "/api/projects/{project}/repository-links/{repository}/checks/{slug}"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects"): Permission.CONFIG_EDIT,
    ("PATCH", "/api/projects/{project}"): Permission.CONFIG_EDIT,
    ("PUT", "/api/projects/{project}/source-links/{source}"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects/{project}/source-links/{source}/retire"): Permission.CONFIG_EDIT,
    ("PUT", "/api/projects/{project}/repository-links/{repository}"): Permission.CONFIG_EDIT,
    ("PATCH", "/api/projects/{project}/repository-links/{repository}"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects/{project}/repository-links/{repository}/retire"): Permission.CONFIG_EDIT,
    ("PUT", "/api/projects/{project}/landing-order"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects/{project}/landing-order/position"): Permission.CONFIG_EDIT,
    ("POST", "/api/projects/{project}/scopes"): Permission.GRAPH_EDIT,
    ("PATCH", "/api/projects/{project}/scopes/{slug}"): Permission.GRAPH_EDIT,
    ("POST", "/api/projects/{project}/scopes/{slug}/retire"): Permission.GRAPH_EDIT,
    ("POST", "/api/projects/{project}/scopes/{slug}/enable"): Permission.GRAPH_EDIT,
    ("POST", "/api/projects/{project}/routines"): Permission.GRAPH_EDIT,
    ("POST", "/api/projects/{project}/garden-proposals"): Permission.CHUNK_CONTROL,
    ("POST", "/api/work-sources/{source}/items"): Permission.CHUNK_CONTROL,
}


def test_every_moved_route_is_still_classified() -> None:
    assert set(_MOVED) <= set(HUMAN)
    assert all(HUMAN[route] != before for route, before in _MOVED.items())


def _concrete(path: str, ids: dict[str, str]) -> str:
    for name, value in ids.items():
        path = path.replace("{" + name + "}", value)
    return path.replace("{", "").replace("}", "")


@pytest.mark.parametrize("role", [Role.CONTRIBUTOR, Role.ADMIN])
def test_a_contributor_and_an_admin_get_the_same_answer_on_every_moved_route(tmp_path: Path, role: Role) -> None:
    hub = build_hub(tmp_path, auth_mode="oauth")
    ids = _seed_fixture(hub)
    root = _cookie(seed_session(hub, seed_user(hub, username="root2", role=Role.SUPERUSER)))
    ids["project"] = hub.client.get("/api/projects", headers=root).json()["projects"][0]["slug"]
    token = seed_session(hub, seed_user(hub, username=f"as-{role.value}", role=role))
    held = expand(role)

    for (method, path), before in _MOVED.items():
        resp = hub.client.request(method, _concrete(path, ids), json={}, headers=_cookie(token))
        refused = resp.status_code == 403
        assert refused == (before not in held), f"{role} {method} {path} -> {resp.status_code}: {resp.text}"
