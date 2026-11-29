"""``GET /api/subscriptions`` — the tenant's subscriptions consolidated by the account fingerprint each sample reports,
seeded through the host and runner fact lanes (component tier)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from blizzard.foundation.fact_kinds import EXTERNAL_SUBSCRIPTION_USAGE_MISSED, EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED
from blizzard.hub.domain.runners.host import IReadHostRegistry
from tests.support.hub_request_auth import bearer
from tests.support.scaffolding import HubHarness, TenantHarness, build_hub, count_queries, seed_runner

_SHARED = "0123456789abcdef" * 4
_OTHER = "fedcba9876543210" * 4


def _windows(pct: float) -> list[dict[str, Any]]:
    return [{"window": "5h", "utilization_pct": pct, "resets_at": "2026-10-13T12:00:00+00:00", "window_seconds": 18000}]


def _sample(seq: int, slug: str, *, at: str, fingerprint: str | None, pct: float = 40.0) -> dict[str, Any]:
    payload: dict[str, Any] = {"slug": slug, "name": slug.title(), "sampled_at": at, "windows": _windows(pct)}
    if fingerprint is not None:
        payload["fingerprint"] = fingerprint
    return {"seq": seq, "kind": EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED, "payload": payload}


def _miss(seq: int, slug: str, *, at: str) -> dict[str, Any]:
    payload = {"slug": slug, "missed_at": at, "reason": "credential_lapsed"}
    return {"seq": seq, "kind": EXTERNAL_SUBSCRIPTION_USAGE_MISSED, "payload": payload}


def _host(target: HubHarness | TenantHarness, name: str, slugs: list[str]) -> dict[str, Any]:
    added = target.client.post("/api/hosts", json={"name": name}).json()
    report = {
        "name": name,
        "workspaces": [{"workspace_id": "w1", "env_capacity": 2}],
        "subscriptions": [{"slug": s, "name": s.title(), "provider": "anthropic"} for s in slugs],
    }
    resp = target.client.post("/api/fleet/host", json=report, headers=bearer(added["token"]))
    assert resp.status_code == 200, resp.text
    return dict(added)


def _push(target: HubHarness | TenantHarness, host: dict[str, Any], *facts: dict[str, Any]) -> None:
    resp = target.client.post("/api/fleet/host/events", json={"facts": list(facts)}, headers=bearer(host["token"]))
    assert resp.status_code == 200, resp.text
    assert resp.json()["rejected"] == []


def _runner(hub: HubHarness, runner_id: str, *, subscription: str | None, host: dict[str, Any] | None = None) -> None:
    token = seed_runner(hub, runner_id)
    if host is not None:
        adopt = hub.client.post(f"/api/hosts/{host['host_id']}/adoptions", json={"runner_ids": [runner_id]})
        assert adopt.status_code == 200, adopt.text
    body: dict[str, Any] = {"runner_id": runner_id, "workspace_id": "w1", "subscription": subscription}
    if host is None:
        body["subscriptions"] = [{"slug": "solo", "name": "Solo", "provider": "openai"}]
    resp = hub.client.post("/api/fleet/runners", json=body, headers=bearer(token))
    assert resp.status_code in (200, 201), resp.text


def _entries(target: HubHarness | TenantHarness) -> list[dict[str, Any]]:
    resp = target.client.get("/api/subscriptions")
    assert resp.status_code == 200, resp.text
    return list(resp.json()["subscriptions"])


def _host_order(target: HubHarness | TenantHarness) -> list[str]:
    """The hosts in the order the registry lists them — added order, ties broken by id."""
    return [h["host_name"] for h in target.client.get("/api/hosts").json()["hosts"]]


def _owners(entry: dict[str, Any]) -> list[tuple[str | None, str]]:
    return [(m["host_name"] or m["runner_id"], m["slug"]) for m in entry["members"]]


def test_two_hosts_merge_under_differing_slugs_and_a_null_fingerprint_stays_alone(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _host(hub, "alpha", ["max", "spare"])
    b = _host(hub, "beta", ["claude"])
    _push(hub, a, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED, pct=10.0))
    _push(hub, a, _sample(2, "spare", at="2026-10-13T08:00:00+00:00", fingerprint=None))
    _push(hub, b, _sample(1, "claude", at="2026-10-13T08:05:00+00:00", fingerprint=_SHARED, pct=20.0))
    _runner(hub, "rn_a", subscription="max", host=a)

    shared, alone = _entries(hub)

    assert (shared["fingerprint"], shared["provider"]) == (_SHARED, "anthropic")
    slug_of = {"alpha": "max", "beta": "claude"}
    assert _owners(shared) == [(name, slug_of[name]) for name in _host_order(hub)]
    assert (shared["sampled_at"], shared["windows"]) == ("2026-10-13T08:05:00+00:00", _windows(20.0))
    (first,) = (m for m in shared["members"] if m["host_name"] == "alpha")
    assert (first["host_id"], first["runner_id"], first["runners"]) == (a["host_id"], None, ["rn_a"])
    assert (alone["fingerprint"], _owners(alone)) == (None, [("alpha", "spare")])
    cards = {h["host_name"]: h["subscription_usage"] for h in hub.client.get("/api/hosts").json()["hosts"]}
    assert [u["runners"] for u in cards["alpha"]] == [m["runners"] for m in (first, alone["members"][0])]


def test_a_lapsed_member_never_outranks_a_fresh_one(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _host(hub, "alpha", ["max"])
    b = _host(hub, "beta", ["claude"])
    _push(hub, a, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED, pct=10.0))
    _push(hub, b, _sample(1, "claude", at="2026-10-13T08:05:00+00:00", fingerprint=_SHARED, pct=20.0))
    _push(hub, b, _miss(2, "claude", at="2026-10-13T08:10:00+00:00"))

    (entry,) = _entries(hub)

    assert (entry["sampled_at"], entry["windows"]) == ("2026-10-13T08:00:00+00:00", _windows(10.0))
    assert {m["host_name"]: (m["condition"], m["miss_reason"], m["missed_at"]) for m in entry["members"]} == {
        "alpha": (None, None, None),
        "beta": ("credential_lapsed", "credential_lapsed", "2026-10-13T08:10:00+00:00"),
    }


def test_a_retired_host_and_a_retired_runner_are_no_members(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    a = _host(hub, "alpha", ["max"])
    b = _host(hub, "beta", ["claude"])
    _push(hub, a, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED))
    _push(hub, b, _sample(1, "claude", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED))
    _runner(hub, "rn_b1", subscription="claude", host=b)
    _runner(hub, "rn_b2", subscription="claude", host=b)
    assert hub.client.post("/api/runners/rn_b2/retire", json={"by": "op"}).status_code == 200
    assert hub.client.post(f"/api/hosts/{a['host_id']}/retire", json={}).status_code == 200

    (entry,) = _entries(hub)

    assert _owners(entry) == [("beta", "claude")]
    assert entry["members"][0]["runners"] == ["rn_b1"]


def test_a_host_less_runner_is_a_member_after_every_host(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _runner(hub, "rn_solo", subscription="solo")
    a = _host(hub, "alpha", ["max"])
    _push(hub, a, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED))
    now = datetime.now(UTC).replace(microsecond=0)
    fact = _sample(1, "solo", at=now.isoformat(), fingerprint=_OTHER)
    resp = hub.client.post("/api/fleet/events", json={"runner_id": "rn_solo", "facts": [fact]})
    assert resp.status_code == 200, resp.text

    hosted, solo = _entries(hub)

    assert _owners(hosted) == [("alpha", "max")]
    (member,) = solo["members"]
    assert (solo["fingerprint"], solo["provider"]) == (_OTHER, "openai")
    assert (member["runner_id"], member["host_id"], member["host_name"], member["runners"]) == (
        "rn_solo",
        None,
        None,
        ["rn_solo"],
    )
    assert member["sampled_at"] == now.isoformat()


def test_another_tenants_subscriptions_are_not_listed(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    mine = hub.add_tenant("mine")
    other = hub.add_tenant("other")
    host = _host(mine, "alpha", ["max"])
    _push(mine, host, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED))

    assert [_owners(e) for e in _entries(mine)] == [[("alpha", "max")]]
    assert _entries(other) == []


def _seed_hosts(hub: HubHarness, names: list[str]) -> None:
    for i, name in enumerate(names):
        host = _host(hub, name, ["max", "spare"])
        _push(hub, host, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED))
        _runner(hub, f"rn_{name}", subscription="max", host=host)
        if i % 2:
            _push(hub, host, _miss(2, "spare", at="2026-10-13T08:00:00+00:00"))


def test_the_read_is_flat_in_statements_across_roster_sizes(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_hosts(hub, ["one"])
    _runner(hub, "rn_solo_1", subscription="solo")
    small = count_queries(hub.engine, lambda: hub.client.get("/api/subscriptions"))
    _seed_hosts(hub, ["two", "three", "four"])
    _runner(hub, "rn_solo_2", subscription="solo")

    large = count_queries(hub.engine, lambda: hub.client.get("/api/subscriptions"))

    assert large == small
    (shared, *_rest) = _entries(hub)
    assert [m["host_name"] for m in shared["members"]] == _host_order(hub)
    assert len(hub.default_adapter(IReadHostRegistry).list_hosts()) == 4
