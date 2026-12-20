"""``GET /api/subscriptions`` — the tenant's subscriptions consolidated by the account fingerprint each sample reports,
seeded through the host and runner fact lanes (component tier)."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tests.support.hub_request_auth import bearer
from tests.support.scaffolding import (
    HubHarness,
    TenantHarness,
    build_hub,
    connection_checkouts,
    count_queries,
    hub_store_connections,
    rebuilt_default_service,
    seed_runner,
)
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.fact_kinds import EXTERNAL_SUBSCRIPTION_USAGE_MISSED, EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED
from winter_fleet.hub.api.subscriptions import SubscriptionLoader
from winter_fleet.hub.domain.kernel.transactions import IHubReadUnits, ReadTransaction
from winter_fleet.hub.domain.runners.host import Host, HostUsage, IReadHostRegistry
from winter_fleet.hub.domain.runners.registration import RunnerRegistration
from winter_fleet.hub.store.internal.host_registry_store import HostRegistryStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore
from winter_fleet.hub.store.scoped import ScopedConnections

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


class _Probe:
    """Which unit each deciding read joined, in call order, and a hook run once after the first read returns — where a
    second connection commits a change."""

    def __init__(self) -> None:
        self.joined: list[tuple[str, ReadTransaction | None]] = []
        self.after_first: Callable[[], None] | None = None

    def saw(self, read: str, transaction: ReadTransaction | None) -> None:
        self.joined.append((read, transaction))
        hook, self.after_first = self.after_first, None
        if hook is not None:
            hook()


class _ProbedHosts(HostRegistryStore):
    def __init__(self, store: ScopedConnections, probe: _Probe) -> None:
        super().__init__(store)
        self._probe = probe

    def list_hosts(self, *, include_retired: bool = False, transaction: ReadTransaction | None = None) -> list[Host]:
        hosts = super().list_hosts(include_retired=include_retired, transaction=transaction)
        self._probe.saw("list_hosts", transaction)
        return hosts

    def usage_of(self, host_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, HostUsage]:
        usage = super().usage_of(host_ids, transaction=transaction)
        self._probe.saw("usage_of", transaction)
        return usage


class _ProbedRunners(RunnerRegistryStore):
    def __init__(self, store: ScopedConnections, probe: _Probe) -> None:
        super().__init__(store)
        self._probe = probe

    def runners_under(
        self, host_ids: Iterable[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, list[RunnerRegistration]]:
        under = super().runners_under(host_ids, transaction=transaction)
        self._probe.saw("runners_under", transaction)
        return under

    def list_runners(
        self,
        *,
        include_retired: bool = False,
        host_id: str | None = None,
        transaction: ReadTransaction | None = None,
    ) -> list[RunnerRegistration]:
        runners = super().list_runners(include_retired=include_retired, host_id=host_id, transaction=transaction)
        self._probe.saw("list_runners", transaction)
        return runners


class _ObservedUnits:
    """The tenant's read units, recording the unit each opened and the connections checked out while it was open."""

    def __init__(self, units: IHubReadUnits, hub: HubHarness) -> None:
        self._units = units
        self._hub = hub
        self.opened: list[ReadTransaction] = []
        self.checkouts: list[int] = []

    @contextmanager
    def read(self) -> Generator[ReadTransaction]:
        with connection_checkouts(self._hub.engine) as checkouts, self._units.read() as unit:
            self.opened.append(unit)
            yield unit
        self.checkouts.append(len(checkouts))


def _loader(hub: HubHarness, probe: _Probe) -> tuple[SubscriptionLoader, _ObservedUnits]:
    conns = hub_store_connections(hub.engine)
    units = _ObservedUnits(hub.default_adapter(IHubReadUnits), hub)
    loader = rebuilt_default_service(
        hub,
        SubscriptionLoader,
        units=units,
        hosts=_ProbedHosts(conns, probe),
        runners=_ProbedRunners(conns, probe),
        clock=hub.default_adapter(IClock),
    )
    return loader, units


def test_every_deciding_read_joins_one_unit_on_one_connection(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_hosts(hub, ["one", "two"])
    probe = _Probe()
    loader, units = _loader(hub, probe)

    loader.load()

    (unit,) = units.opened
    assert [read for read, _ in probe.joined] == ["list_hosts", "usage_of", "runners_under", "list_runners"]
    assert all(joined is unit for _, joined in probe.joined)
    assert units.checkouts == [1]


def test_a_commit_between_the_reads_reaches_only_the_next_request(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    alpha = _host(hub, "alpha", ["max"])
    _push(hub, alpha, _sample(1, "max", at="2026-10-13T08:00:00+00:00", fingerprint=_SHARED, pct=10.0))
    _runner(hub, "rn_before", subscription="max", host=alpha)
    probe = _Probe()
    loader, _units = _loader(hub, probe)

    def commit_change() -> None:
        _runner(hub, "rn_after", subscription="max", host=alpha)
        _push(hub, alpha, _sample(2, "max", at="2026-10-13T09:00:00+00:00", fingerprint=_SHARED, pct=90.0))

    probe.after_first = commit_change
    (before,) = loader.load()
    (after,) = loader.load()

    assert [list(m.runners) for m in before.members] == [["rn_before"]]
    assert before.windows[0].utilization_pct == 10.0
    assert [sorted(m.runners) for m in after.members] == [["rn_after", "rn_before"]]
    assert after.windows[0].utilization_pct == 90.0
