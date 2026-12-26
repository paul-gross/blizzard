"""The host record, its credential, and the host verbs at the hub (component tier).

A host's bearer token reaches exactly the six ``/api/fleet/host*`` routes; a runner's token reaches none of them, and
every other ``/api/fleet`` route refuses a host's. The operator verbs live under ``/api/hosts``."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support.scaffolding import (
    HubHarness,
    TenantHarness,
    build_hub,
    count_queries,
    emitted_events,
    hub_store_connections,
    pointer_token,
    seed_runner,
)
from winter_fleet.hub.config_defaults import DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS
from winter_fleet.hub.domain.execution.fleet import FleetService
from winter_fleet.hub.domain.runners.host import IReadHostRegistry
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore

_YAML = """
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

_REPORT: dict[str, Any] = {
    "name": "box",
    "url": "http://box.local:9000",
    "redirect_uris": ["http://box.local:9000/auth/callback"],
    "workspaces": [{"workspace_id": "w1", "env_capacity": 2}],
    "subscriptions": [{"slug": "claude-max", "name": "Claude Max", "provider": "anthropic"}],
}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _add_host(hub: HubHarness | TenantHarness, name: str = "box", **body: Any) -> dict[str, Any]:
    resp = hub.client.post("/api/hosts", json={"name": name, **body})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _host_frames(hub: HubHarness, since: int = 0) -> list[dict[str, str]]:
    return [e for e in emitted_events(hub, since=since) if e["event"] == "host-changed"]


def _last_event_id(hub: HubHarness) -> int:
    events = emitted_events(hub)
    return int(events[-1]["id"]) if events else 0


def _held_chunk(hub: HubHarness, runner_id: str) -> str:
    assert hub.client.post("/api/graphs", json={"definition_yaml": _YAML}).status_code == 201
    chunk_id = hub.client.post(
        "/api/chunks", json={"tokens": [pointer_token({"source": "default", "ref": "664"})]}
    ).json()["chunk_id"]
    assert hub.client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
    claim = hub.client.post(
        "/api/fleet/routes",
        json={"chunk_id": chunk_id, "runner_id": runner_id, "workspace_id": "w1", "environment_ids": ["e1"]},
    )
    assert claim.status_code == 201, claim.text
    return str(chunk_id)


def test_workspace_claim_limit_round_trips_and_old_reports_default_to_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    host = _add_host(hub)
    headers = _bearer(host["token"])
    report = {
        **_REPORT,
        "workspaces": [
            {"workspace_id": "multi", "env_capacity": 4, "claim_limit": 3},
            {"workspace_id": "empty", "env_capacity": 0, "claim_limit": 0},
            {"workspace_id": "old", "env_capacity": 2},
        ],
    }
    assert hub.client.post("/api/fleet/host", json=report, headers=headers).status_code == 200
    workspaces = hub.client.get(f"/api/hosts/{host['host_id']}").json()["workspaces"]
    assert [w["claim_limit"] for w in workspaces] == [3, 0, 1]


def test_add_prints_a_prefixed_id_and_a_token_once_and_lists_the_host_never_connected(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    added = _add_host(hub)

    assert added["host_id"].startswith("hs_")
    assert added["token"]
    listed = hub.client.get("/api/hosts").json()["hosts"]
    assert [h["host_id"] for h in listed] == [added["host_id"]]
    assert listed[0]["connection"] == "never_connected"
    assert listed[0]["registered_at"] is None
    assert "token" not in listed[0]
    assert hub.client.get(f"/api/hosts/{added['host_id']}").json() == listed[0]
    frames = _host_frames(hub)
    assert len(frames) == 1
    assert json.loads(frames[0]["data"]) == {
        "host_id": added["host_id"],
        "host_name": "box",
        "kind": "added",
        "by": "operator",
    }


def test_host_moves_order_both_registries_and_notify_the_board(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    for runner in ("alone", "rn_a", "rn_b", "rn_c"):
        seed_runner(hub, runner)
    a = _add_host(hub, "a", adopt=["rn_a"])["host_id"]
    b = _add_host(hub, "b", adopt=["rn_b", "rn_c"])["host_id"]
    since = _last_event_id(hub)
    moved = hub.client.post(f"/api/hosts/{b}/move", json={"front": True})
    assert moved.status_code == 200, moved.text
    assert moved.json()["host_id"] == b
    assert [json.loads(frame["data"]) for frame in _host_frames(hub, since)] == [
        {"host_id": b, "host_name": "b", "kind": "moved", "by": "operator"}
    ]
    c = _add_host(hub, "c")["host_id"]

    def order() -> list[str]:
        return [host["host_id"] for host in hub.client.get("/api/hosts").json()["hosts"]]

    assert order() == [b, a, c]
    assert [r["runner_id"] for r in hub.client.get("/api/runners").json()["runners"]] == [
        "rn_b",
        "rn_c",
        "rn_a",
        "alone",
    ]
    assert hub.client.post(f"/api/hosts/{c}/move", json={"before": a}).status_code == 200
    assert order() == [b, c, a]
    assert hub.client.post(f"/api/hosts/{b}/move", json={"after": a}).status_code == 200
    assert order() == [c, a, b]


def test_refused_host_moves_preserve_order_and_publish_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    live = _add_host(hub)["host_id"]
    retired = _add_host(hub, "gone")["host_id"]
    assert hub.client.post(f"/api/hosts/{retired}/retire", json={}).status_code == 200
    since = _last_event_id(hub)
    url = f"/api/hosts/{live}/move"
    for unavailable in ("missing", retired):
        assert hub.client.post(f"/api/hosts/{unavailable}/move", json={"front": True}).status_code == 404
        assert hub.client.post(url, json={"after": unavailable}).status_code == 404
    for body in ({}, {"front": False}, {"before": live}, {"after": live}, {"front": True, "after": "missing"}):
        assert hub.client.post(url, json=body).status_code == 422
    assert _host_frames(hub, since) == []
    assert [h["host_id"] for h in hub.client.get("/api/hosts").json()["hosts"]] == [live]


def test_a_blank_name_is_refused_and_a_live_name_is_taken(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _add_host(hub)

    assert hub.client.post("/api/hosts", json={"name": "  "}).status_code == 422
    taken = hub.client.post("/api/hosts", json={"name": "box"})
    assert taken.status_code == 409
    assert taken.headers["content-type"] == "application/problem+json"
    assert taken.json()["type"] == "urn:blizzard:problem:host-name-taken"
    assert taken.json()["instance"] == "/api/hosts"
    assert "box" in taken.text
    assert len(hub.client.get("/api/hosts").json()["hosts"]) == 1


def test_add_host_unknown_runner_is_a_problem_and_adds_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    response = hub.client.post("/api/hosts", json={"name": "box", "adopt": ["rn_missing"]})
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == "urn:blizzard:problem:runner-not-found"
    assert response.json()["detail"] == "unknown runner rn_missing"
    assert hub.client.get("/api/hosts").json()["hosts"] == []


def test_a_retired_hosts_name_can_be_held_again(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    first = _add_host(hub)
    assert hub.client.post(f"/api/hosts/{first['host_id']}/retire", json={}).status_code == 200

    second = _add_host(hub)

    assert second["host_id"] != first["host_id"]


def test_unknown_host_is_a_404_on_every_by_id_verb(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    assert hub.client.get("/api/hosts/hs_nope").status_code == 404
    runners = {"runner_ids": ["rn_x"]}
    assert hub.client.post("/api/hosts/hs_nope/adoptions", json=runners).status_code == 404
    assert hub.client.post("/api/hosts/hs_nope/releases", json=runners).status_code == 404
    assert hub.client.post("/api/hosts/hs_nope/enrollments").status_code == 404
    assert hub.client.post("/api/hosts/hs_nope/token-revocations", json={}).status_code == 404
    assert hub.client.post("/api/hosts/hs_nope/retire", json={}).status_code == 404


def test_two_identical_reports_publish_one_frame_and_the_first_stamps_registered_at(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    since = _last_event_id(hub)

    first = hub.client.post("/api/fleet/host", json=_REPORT, headers=_bearer(added["token"]))
    second = hub.client.post("/api/fleet/host", json=_REPORT, headers=_bearer(added["token"]))

    assert first.status_code == second.status_code == 200, first.text
    assert first.json()["registered_at"] is not None
    assert first.json()["host_id"] == added["host_id"]
    assert first.json()["tenant_id"]
    assert first.json()["host_name"] == "box"
    frames = _host_frames(hub, since)
    assert len(frames) == 1
    assert json.loads(frames[0]["data"])["kind"] == "reported"


def test_a_changed_report_or_one_after_going_offline_publishes_again(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    headers = _bearer(added["token"])
    hub.client.post("/api/fleet/host", json=_REPORT, headers=headers)
    since = _last_event_id(hub)

    hub.client.post("/api/fleet/host", json={**_REPORT, "url": "http://other:1"}, headers=headers)
    assert len(_host_frames(hub, since)) == 1

    hub.client.post("/api/fleet/host", json={**_REPORT, "url": "http://other:1"}, headers=headers)
    assert len(_host_frames(hub, since)) == 1

    hub.clock.advance(timedelta(seconds=DEFAULT_RUNNER_OFFLINE_AFTER_SECONDS + 1))
    hub.client.post("/api/fleet/host", json={**_REPORT, "url": "http://other:1"}, headers=headers)
    assert len(_host_frames(hub, since)) == 2

    hub.client.post("/api/fleet/host", json={**_REPORT, "url": "http://other:1", "workspaces": []}, headers=headers)
    assert len(_host_frames(hub, since)) == 3


def test_the_report_replaces_what_the_hub_holds_whole(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    headers = _bearer(added["token"])

    hub.client.post("/api/fleet/host", json=_REPORT, headers=headers)
    hub.client.post("/api/fleet/host", json={"name": "box", "url": "http://x", "workspaces": []}, headers=headers)

    view = hub.client.get(f"/api/hosts/{added['host_id']}").json()
    assert view["url"] == "http://x"
    assert view["workspaces"] == []
    assert view["subscriptions"] == []
    assert view["redirect_uris"] == []
    assert view["connection"] == "online"


def test_a_reports_urls_read_back_in_order_beside_the_unchanged_url(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    urls = ["http://box.local:9000", "http://box.tail:9000"]

    hub.client.post("/api/fleet/host", json={**_REPORT, "urls": urls}, headers=_bearer(added["token"]))

    view = hub.client.get(f"/api/hosts/{added['host_id']}").json()
    assert view["urls"] == urls
    assert view["url"] == "http://box.local:9000"


def test_a_report_without_urls_reads_back_as_its_one_url(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)

    hub.client.post("/api/fleet/host", json=_REPORT, headers=_bearer(added["token"]))

    assert hub.client.get(f"/api/hosts/{added['host_id']}").json()["urls"] == ["http://box.local:9000"]


def test_a_reported_name_another_live_host_holds_is_not_recorded(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _add_host(hub, "alpha")
    beta = _add_host(hub, "beta")

    resp = hub.client.post("/api/fleet/host", json={**_REPORT, "name": "alpha"}, headers=_bearer(beta["token"]))

    assert resp.status_code == 200, resp.text
    assert resp.json()["host_name"] == "beta"


def test_a_blank_reported_name_keeps_the_held_one_and_a_free_one_renames(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub, "alpha")
    headers = _bearer(added["token"])

    assert (
        hub.client.post("/api/fleet/host", json={**_REPORT, "name": " "}, headers=headers).json()["host_name"]
        == "alpha"
    )
    assert (
        hub.client.post("/api/fleet/host", json={**_REPORT, "name": "gamma"}, headers=headers).json()["host_name"]
        == "gamma"
    )


def test_a_host_adds_a_runner_under_itself_and_reads_its_runners(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    headers = _bearer(added["token"])
    since = _last_event_id(hub)

    created = hub.client.post("/api/fleet/host/runners", json={"name": "r-one"}, headers=headers)

    assert created.status_code == 201, created.text
    runner_id = created.json()["runner_id"]
    assert runner_id.startswith("rn_")
    assert created.json()["token"]
    shown = hub.client.get(f"/api/runners/{runner_id}").json()
    assert shown["host_id"] == added["host_id"]
    record = hub.client.get("/api/fleet/host", headers=headers).json()
    assert record["runners"] == [{"runner_id": runner_id, "runner_name": "r-one"}]
    assert any(e["event"] == "runner-changed" and "added" in e["data"] for e in emitted_events(hub, since=since))
    assert hub.client.get(f"/api/hosts/{added['host_id']}").json()["runner_ids"] == [runner_id]


def test_the_runner_a_host_adds_registers_with_its_own_token(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    created = hub.client.post("/api/fleet/host/runners", json={"name": "r-one"}, headers=_bearer(added["token"])).json()

    resp = hub.client.post("/api/fleet/runners", json={"workspace_id": "w1"}, headers=_bearer(created["token"]))

    assert resp.status_code == 201, resp.text


def test_a_host_token_reaches_no_other_fleet_route_and_a_runner_token_reaches_no_host_route(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    runner_token = seed_runner(hub, "r1")
    host = _bearer(added["token"])
    runner = _bearer(runner_token)

    assert hub.client.post("/api/fleet/runners", json={"workspace_id": "w1"}, headers=host).status_code == 401
    assert hub.client.get("/api/fleet/runners/r1", headers=host).status_code == 401
    assert hub.client.get("/api/fleet/queue/peek", headers=host).status_code == 401
    assert (
        hub.client.post("/api/fleet/routes", json={"chunk_id": "ch_x", "runner_id": "r1"}, headers=host).status_code
        == 401
    )
    assert hub.client.get("/api/fleet/host", headers=runner).status_code == 401
    assert hub.client.post("/api/fleet/host", json=_REPORT, headers=runner).status_code == 401
    assert hub.client.post("/api/fleet/host/runners", json={"name": "x"}, headers=runner).status_code == 401
    assert hub.client.post("/api/fleet/host/runners/r1/retire", json={}, headers=runner).status_code == 401
    assert hub.client.get("/api/fleet/host").status_code == 401


def test_a_host_token_is_no_operator_credential(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)

    resp = hub.client.post("/api/runners", json={"name": "r"}, headers=_bearer(added["token"]))

    assert resp.status_code == 403


def test_adopt_places_a_standalone_runner_and_refuses_it_a_second_time(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    seed_runner(hub, "rn_a")
    seed_runner(hub, "rn_b")
    url = f"/api/hosts/{added['host_id']}/adoptions"

    ok = hub.client.post(url, json={"runner_ids": ["rn_a"]})
    again = hub.client.post(url, json={"runner_ids": ["rn_a"]})
    other = _add_host(hub, "other")
    elsewhere = hub.client.post(f"/api/hosts/{other['host_id']}/adoptions", json={"runner_ids": ["rn_a"]})

    assert ok.status_code == 200, ok.text
    assert ok.json()["runner_ids"] == ["rn_a"]
    assert again.status_code == 409
    assert elsewhere.status_code == 409
    assert hub.client.get("/api/runners/rn_a").json()["host_id"] == added["host_id"]
    assert hub.client.get("/api/runners/rn_b").json()["host_id"] is None


def test_adopt_is_all_or_none_and_refuses_a_retired_or_unknown_runner(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    seed_runner(hub, "rn_a")
    seed_runner(hub, "rn_dead")
    assert hub.client.post("/api/runners/rn_dead/retire", json={"by": "op"}).status_code == 200
    url = f"/api/hosts/{added['host_id']}/adoptions"

    assert hub.client.post(url, json={"runner_ids": ["rn_a", "rn_dead"]}).status_code == 409
    assert hub.client.post(url, json={"runner_ids": ["rn_a", "rn_nobody"]}).status_code == 404
    assert hub.client.get(f"/api/hosts/{added['host_id']}").json()["runner_ids"] == []


def test_another_tenants_runner_is_unknown_to_adopt_and_to_add_adopt(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    mine = hub.add_tenant("mine")
    other = hub.add_tenant("other")
    added = _add_host(mine)
    foreign = _add_host(other)["host_id"]
    assert mine.client.post(f"/api/hosts/{added['host_id']}/move", json={"before": foreign}).status_code == 404
    seed_runner(other, other.runner_id("r1"), register=False)

    adopt = mine.client.post(f"/api/hosts/{added['host_id']}/adoptions", json={"runner_ids": [other.runner_id("r1")]})
    add = mine.client.post("/api/hosts", json={"name": "second", "adopt": [other.runner_id("r1")]})

    assert adopt.status_code == add.status_code == 404
    assert "another tenant" not in adopt.text + add.text
    assert [h["host_name"] for h in mine.client.get("/api/hosts").json()["hosts"]] == ["box"]
    assert other.client.get(f"/api/runners/{other.runner_id('r1')}").json()["host_id"] is None


def test_add_with_adopt_places_runners_in_one_write_and_a_refusal_adds_no_host(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    seed_runner(hub, "rn_a")
    seed_runner(hub, "rn_b")

    refused = hub.client.post("/api/hosts", json={"name": "bad", "adopt": ["rn_a", "rn_missing"]})
    assert refused.status_code == 404
    assert hub.client.get("/api/hosts").json()["hosts"] == []

    added = _add_host(hub, "good", adopt=["rn_a", "rn_b"])
    assert added["adopted"] == ["rn_a", "rn_b"]
    assert hub.client.get(f"/api/hosts/{added['host_id']}").json()["runner_ids"] == ["rn_a", "rn_b"]

    again = hub.client.post("/api/hosts", json={"name": "worse", "adopt": ["rn_a"]})
    assert again.status_code == 409
    assert [h["host_name"] for h in hub.client.get("/api/hosts").json()["hosts"]] == ["good"]


def test_release_keeps_the_runners_id_and_token(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    token = seed_runner(hub, "rn_a")
    hub.client.post(f"/api/hosts/{added['host_id']}/adoptions", json={"runner_ids": ["rn_a"]})

    released = hub.client.post(f"/api/hosts/{added['host_id']}/releases", json={"runner_ids": ["rn_a"]})

    assert released.status_code == 200, released.text
    assert released.json()["runner_ids"] == []
    assert hub.client.get("/api/runners/rn_a").json()["host_id"] is None
    registered = hub.client.post("/api/fleet/runners", json={"workspace_id": "w1"}, headers=_bearer(token))
    assert registered.status_code == 201
    assert registered.json()["runner_id"] == "rn_a"
    host_view = hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).json()
    assert host_view["runners"] == []


def test_release_refuses_a_runner_that_does_not_stand_under_the_host(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    seed_runner(hub, "rn_a")

    resp = hub.client.post(f"/api/hosts/{added['host_id']}/releases", json={"runner_ids": ["rn_a"]})

    assert resp.status_code == 404


def test_revoke_token_refuses_the_old_token_by_name_and_enroll_issues_a_new_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    assert hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).status_code == 200

    revoked = hub.client.post(f"/api/hosts/{host_id}/token-revocations", json={})
    again = hub.client.post(f"/api/hosts/{host_id}/token-revocations", json={})
    refused = hub.client.get("/api/fleet/host", headers=_bearer(added["token"]))
    enrolled = hub.client.post(f"/api/hosts/{host_id}/enrollments")

    assert revoked.status_code == 201, revoked.text
    assert revoked.json()["host"]["enrolled"] is False
    assert again.status_code == 409
    assert refused.status_code == 401
    assert "revoked" in refused.text
    assert enrolled.status_code == 201
    assert enrolled.json()["token"] != added["token"]
    assert hub.client.get("/api/fleet/host", headers=_bearer(enrolled.json()["token"])).status_code == 200
    assert hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).status_code == 401


def test_enroll_rotates_a_held_token(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)

    new = hub.client.post(f"/api/hosts/{added['host_id']}/enrollments").json()["token"]

    assert hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).status_code == 401
    assert hub.client.get("/api/fleet/host", headers=_bearer(new)).status_code == 200


def test_retire_revokes_the_credential_and_a_retired_hosts_token_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    headers = _bearer(added["token"])
    hub.client.post("/api/fleet/host", json=_REPORT, headers=headers)
    since = _last_event_id(hub)

    retired = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})
    rerun = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})

    assert retired.status_code == 200, retired.text
    assert retired.json()["host"]["retired"] is True
    assert retired.json()["host"]["retired_by"] == "operator"
    assert rerun.status_code == 200
    assert hub.client.get("/api/fleet/host", headers=headers).status_code == 401
    assert hub.client.post(f"/api/hosts/{host_id}/enrollments").status_code == 409
    assert hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": ["rn_a"]}).status_code in {404, 409}
    assert [h["host_id"] for h in hub.client.get("/api/hosts").json()["hosts"]] == []
    assert len(hub.client.get("/api/hosts", params={"include_retired": "true"}).json()["hosts"]) == 1
    assert len([f for f in _host_frames(hub, since) if "retired" in f["data"]]) == 1


def test_a_token_enrolled_on_a_retired_host_is_refused_403(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    hub.client.post(f"/api/hosts/{host_id}/retire", json={})
    hosts = HostRegistryStore(hub_store_connections(hub.engine))
    from winter_fleet.foundation.tokens import TokenHash
    from winter_fleet.hub.domain.runners.host import HostTokenRotation

    hosts.rotate_token(HostTokenRotation(host_id, TokenHash("late").hex, hub.clock.now(), "racer"))

    resp = hub.client.get("/api/fleet/host", headers=_bearer("late"))

    assert resp.status_code == 403


def test_retire_refuses_while_a_runner_under_the_host_holds_a_chunk_unless_forced(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    seed_runner(hub, "rn_a")
    seed_runner(hub, "rn_b")
    hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": ["rn_a", "rn_b"]})
    chunk_id = _held_chunk(hub, "rn_a")

    refused = hub.client.post(f"/api/hosts/{host_id}/retire", json={})

    assert refused.status_code == 409
    assert chunk_id in refused.text
    assert "rn_a" in refused.text
    assert hub.client.get(f"/api/hosts/{host_id}").json()["retired"] is False
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is False
    assert hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).status_code == 200

    forced = hub.client.post(f"/api/hosts/{host_id}/retire", json={"force": True})

    assert forced.status_code == 200, forced.text
    assert forced.json()["released_chunk_ids"] == [chunk_id]
    assert hub.client.get(f"/api/hosts/{host_id}").json()["retired"] is True
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is True
    assert hub.client.get("/api/runners/rn_b").json()["retired"] is True
    assert hub.client.get("/api/fleet/host", headers=_bearer(added["token"])).status_code == 401


def test_a_rerun_over_a_retired_host_retires_the_runners_a_crash_left_unretired(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    seed_runner(hub, "rn_a")
    hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": ["rn_a"]})
    host = hub.default_adapter(IReadHostRegistry).get_host(host_id)
    assert host is not None
    fact = host.retire({}, force=True, by="op", at=hub.clock.now())
    HostRegistryStore(hub_store_connections(hub.engine)).record_retirement(
        HostLifecycleVersion(host_id, host.lifecycle_version), fact=fact, at=hub.clock.now(), by="op"
    )
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is False

    rerun = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})

    assert rerun.status_code == 200, rerun.text
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is True


def test_a_runner_gaining_a_route_after_the_check_is_a_409_and_the_committed_host_retirement_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    seed_runner(hub, "rn_a")
    hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": ["rn_a"]})
    chunk_id = _held_chunk(hub, "rn_a")
    fleet = hub.default_adapter(FleetService)
    real = fleet.holdings_of

    def stale_first(runner_ids: Iterable[str]) -> dict[str, list[Route]]:
        # The host's own read, taken before the runner gained its route; the runner's retire reads ``holdings`` live.
        return {runner_id: [] for runner_id in real(runner_ids)}

    monkeypatch.setattr(fleet, "holdings_of", stale_first)
    since = _last_event_id(hub)

    refused = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})

    assert refused.status_code == 409, refused.text
    assert chunk_id in refused.json()["detail"]
    assert "rn_a" in refused.json()["detail"]
    assert hub.client.get(f"/api/hosts/{host_id}").json()["retired"] is True
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is False
    assert len([f for f in _host_frames(hub, since) if "retired" in f["data"]]) == 1


def test_a_rerun_over_a_crash_left_runner_holding_a_chunk_is_a_409(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    host_id = added["host_id"]
    seed_runner(hub, "rn_a")
    hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": ["rn_a"]})
    chunk_id = _held_chunk(hub, "rn_a")
    host = hub.default_adapter(IReadHostRegistry).get_host(host_id)
    assert host is not None
    fact = host.retire({}, force=True, by="op", at=hub.clock.now())
    HostRegistryStore(hub_store_connections(hub.engine)).record_retirement(
        HostLifecycleVersion(host_id, host.lifecycle_version), fact=fact, at=hub.clock.now(), by="op"
    )

    rerun = hub.client.post(f"/api/hosts/{host_id}/retire", json={"by": "op"})

    assert rerun.status_code == 409, rerun.text
    assert chunk_id in rerun.json()["detail"]
    assert hub.client.get("/api/runners/rn_a").json()["retired"] is False


def test_a_host_retires_a_runner_under_itself_and_no_other(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    other = _add_host(hub, "other")
    headers = _bearer(added["token"])
    mine = hub.client.post("/api/fleet/host/runners", json={"name": "mine"}, headers=headers).json()["runner_id"]
    theirs = hub.client.post(
        "/api/fleet/host/runners", json={"name": "theirs"}, headers=_bearer(other["token"])
    ).json()["runner_id"]
    seed_runner(hub, "rn_alone")

    assert hub.client.post(f"/api/fleet/host/runners/{theirs}/retire", json={}, headers=headers).status_code == 404
    assert hub.client.post("/api/fleet/host/runners/rn_alone/retire", json={}, headers=headers).status_code == 404
    assert hub.client.post("/api/fleet/host/runners/rn_nobody/retire", json={}, headers=headers).status_code == 404
    retired = hub.client.post(f"/api/fleet/host/runners/{mine}/retire", json={"by": "box"}, headers=headers)

    assert retired.status_code == 200, retired.text
    assert retired.json()["runner"]["retired"] is True
    assert hub.client.get("/api/fleet/host", headers=headers).json()["runners"] == []


def test_a_host_refuses_to_retire_a_runner_holding_a_chunk_unless_forced(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)
    headers = _bearer(added["token"])
    seed_runner(hub, "rn_a")
    hub.client.post(f"/api/hosts/{added['host_id']}/adoptions", json={"runner_ids": ["rn_a"]})
    chunk_id = _held_chunk(hub, "rn_a")

    refused = hub.client.post("/api/fleet/host/runners/rn_a/retire", json={}, headers=headers)
    forced = hub.client.post("/api/fleet/host/runners/rn_a/retire", json={"force": True}, headers=headers)

    assert refused.status_code == 409
    assert chunk_id in refused.text
    assert forced.status_code == 200
    assert forced.json()["released_chunk_ids"] == [chunk_id]


def test_a_runner_added_under_an_unknown_or_retired_host_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    added = _add_host(hub)

    assert hub.client.post("/api/runners", json={"name": "r", "host_id": "hs_nope"}).status_code == 404
    ok = hub.client.post("/api/runners", json={"name": "r", "host_id": added["host_id"]})
    assert ok.status_code == 201, ok.text
    assert hub.client.get(f"/api/runners/{ok.json()['runner_id']}").json()["host_id"] == added["host_id"]
    hub.client.post(f"/api/hosts/{added['host_id']}/retire", json={"force": True})
    assert hub.client.post("/api/runners", json={"name": "r2", "host_id": added["host_id"]}).status_code == 409


def test_hosts_are_tenant_scoped(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    mine = hub.add_tenant("mine")
    other = hub.add_tenant("other")
    added = _add_host(mine)

    assert other.client.get("/api/hosts").json()["hosts"] == []
    assert other.client.get(f"/api/hosts/{added['host_id']}").status_code == 404
    assert other.client.post(f"/api/hosts/{added['host_id']}/retire", json={}).status_code == 404
    assert hub.app is not None
    record = TestClient(hub.app).get("/api/fleet/host", headers=_bearer(added["token"])).json()
    assert record["tenant_id"] == mine.tenant
    assert other.client.post("/api/hosts", json={"name": "box"}).status_code == 201


def test_a_host_token_resolves_in_its_own_tenant_and_a_header_naming_another_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    mine = hub.add_tenant("mine")
    other = hub.add_tenant("other")
    added = _add_host(mine)

    resp = mine.client.get("/api/fleet/host", headers={**_bearer(added["token"]), "X-Winter-Tenant": other.tenant})

    assert resp.status_code == 400


def _host_with_runners(hub: HubHarness, name: str, runner_ids: list[str]) -> str:
    host_id = str(hub.client.post("/api/hosts", json={"name": name}).json()["host_id"])
    for runner_id in runner_ids:
        seed_runner(hub, runner_id)
    if runner_ids:
        adopt = hub.client.post(f"/api/hosts/{host_id}/adoptions", json={"runner_ids": runner_ids})
        assert adopt.status_code == 200, adopt.text
    return host_id


def test_list_hosts_statements_are_flat_in_the_hosts_and_each_item_equals_its_detail(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    first = _host_with_runners(hub, "one", ["rn_1a", "rn_1b"])
    assert hub.client.post("/api/runners/rn_1a/retire", json={"by": "op"}).status_code == 200
    one_host = count_queries(hub.engine, lambda: hub.client.get("/api/hosts"))
    others = [
        _host_with_runners(hub, "two", ["rn_2a"]),
        _host_with_runners(hub, "three", []),
        _host_with_runners(hub, "four", ["rn_4a", "rn_4b"]),
    ]
    seed_runner(hub, "rn_standalone")

    several = count_queries(hub.engine, lambda: hub.client.get("/api/hosts"))
    listed = hub.client.get("/api/hosts").json()["hosts"]

    # The empty host adds no singular read, so the extra hosts cost nothing in statements.
    assert several == one_host
    by_id = {h["host_id"]: h for h in listed}
    assert set(by_id) == {first, *others}
    for item in listed:
        assert item == hub.client.get(f"/api/hosts/{item['host_id']}").json()
    assert by_id[first]["runner_ids"] == ["rn_1a", "rn_1b"]
    assert by_id[others[1]]["runner_ids"] == []


def test_list_hosts_with_retired_keeps_a_retired_hosts_runners(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    live = _host_with_runners(hub, "live", ["rn_l"])
    gone = _host_with_runners(hub, "gone", ["rn_g"])
    assert hub.client.post(f"/api/hosts/{gone}/retire", json={}).status_code == 200

    default = hub.client.get("/api/hosts").json()["hosts"]
    everything = hub.client.get("/api/hosts?include_retired=true").json()["hosts"]

    assert [h["host_id"] for h in default] == [live]
    assert {h["host_id"]: h["runner_ids"] for h in everything} == {live: ["rn_l"], gone: ["rn_g"]}
    for item in everything:
        assert item == hub.client.get(f"/api/hosts/{item['host_id']}").json()
