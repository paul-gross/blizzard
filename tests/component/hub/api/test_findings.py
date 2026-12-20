"""Finding routes — the read half and the human-driven exit verbs,
component tier.

The read half proves a routine's live findings under one scope, and nothing else, seeded
through ``FindingStore``. The exit routes prove each verb is reachable, refuses a missing
note, and exits many findings in one call, read back through ``GET /findings/{id}``."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import insert

from tests.support.finding_units import seed_fact
from tests.support.scaffolding import HubHarness, build_hub, default_project, hub_scoped, hub_store_connections, stamp
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingStore

_NOW = datetime(2026, 7, 16, 12, 0, 0, tzinfo=UTC)


def _seed_scope(hub: HubHarness, slug: str) -> None:
    with hub.engine.begin() as conn:
        conn.execute(insert(s.scopes).values(stamp(s.scopes, slug=slug, description="", created_at=_NOW)))


def test_list_returns_a_routines_live_findings_under_one_scope_and_nothing_else(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    _seed_scope(hub, "other-scope")
    findings = FindingStore(hub_store_connections(hub.engine))
    findings.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    # Same routine, different scope — must not appear.
    findings.add(
        "fin_2",
        project_id=project,
        routine_name="nightly",
        scope_slug="other-scope",
        class_="stale-docstring",
        locus="b.py:2",
        summary="s2",
        introduced=None,
        at=_NOW,
    )
    # Same scope, different routine — must not appear.
    findings.add(
        "fin_3",
        project_id=project,
        routine_name="weekly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="c.py:3",
        summary="s3",
        introduced=None,
        at=_NOW,
    )
    # Same routine and scope, but gone — excluded unless include_gone.
    findings.add(
        "fin_4",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="dead-code",
        locus="d.py:4",
        summary="s4",
        introduced=None,
        at=_NOW,
    )
    seed_fact(hub_store_connections(hub.engine), "fin_4", kind="gone", at=_NOW, note="no longer reproduces")

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard"})

    assert resp.status_code == 200, resp.text
    assert [row["finding_id"] for row in resp.json()["findings"]] == ["fin_1"]

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard", "include_gone": True})
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1", "fin_4"}


def test_list_reads_a_delivered_finding_only_with_include_gone(tmp_path: Path) -> None:
    """`delivered` is neither `live` nor absent from the read verb — it
    behaves like every other exited state on `GET /api/findings`, unlike the fleet-scoped
    bucket route, which surfaces it unconditionally."""
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    findings = FindingStore(hub_store_connections(hub.engine))
    findings.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    seed_fact(
        hub_store_connections(hub.engine), "fin_1", kind="delivered", at=_NOW, note="delivered by hub:1", actor="u_1"
    )

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["findings"] == []

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard", "include_gone": True})
    assert resp.status_code == 200, resp.text
    (row,) = resp.json()["findings"]
    assert (row["finding_id"], row["state"], row["live"]) == ("fin_1", "delivered", False)


def test_list_widens_across_the_four_routine_scope_combinations(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    _seed_scope(hub, "other-scope")
    store = FindingStore(hub_store_connections(hub.engine))
    store.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    store.add(
        "fin_2",
        project_id=project,
        routine_name="nightly",
        scope_slug="other-scope",
        class_="stale-docstring",
        locus="b.py:2",
        summary="s2",
        introduced=None,
        at=_NOW,
    )
    store.add(
        "fin_3",
        project_id=project,
        routine_name="weekly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="c.py:3",
        summary="s3",
        introduced=None,
        at=_NOW,
    )

    # named routine, named scope
    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1"}

    # named routine, absent scope
    resp = hub.client.get("/api/findings", params={"routine": "nightly"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1", "fin_2"}

    # absent routine, named scope
    resp = hub.client.get("/api/findings", params={"scope": "blizzard"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1", "fin_3"}

    # absent routine, absent scope
    resp = hub.client.get("/api/findings")
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1", "fin_2", "fin_3"}


def test_list_narrows_to_source(tmp_path: Path) -> None:
    """`source` further narrows a `GET /api/findings` read, independent
    of `routine`/`scope` — absent reads both sources."""
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    store = FindingStore(hub_store_connections(hub.engine))
    store.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    with hub.engine.begin() as conn:
        conn.execute(
            insert(s.findings).values(
                stamp(
                    s.findings,
                    finding_id="fin_review",
                    routine_name=None,
                    scope_slug="blizzard",
                    class_="correctness",
                    locus="b.py:1",
                    summary="s2",
                    source="review",
                    severity="should-fix",
                    raised_by_chunk_id="ch_1",
                )
            )
        )
        conn.execute(
            insert(s.finding_facts).values(
                stamp(s.finding_facts, finding_id="fin_review", kind="add", recorded_at=_NOW)
            )
        )

    resp = hub.client.get("/api/findings", params={"scope": "blizzard", "source": "review"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_review"}

    resp = hub.client.get("/api/findings", params={"scope": "blizzard", "source": "routine"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1"}

    resp = hub.client.get("/api/findings", params={"scope": "blizzard"})
    assert resp.status_code == 200, resp.text
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1", "fin_review"}


def test_list_include_gone_behaves_the_same_across_routine_absent_combinations(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    store = FindingStore(hub_store_connections(hub.engine))
    store.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    seed_fact(hub_store_connections(hub.engine), "fin_1", kind="gone", at=_NOW, note="no longer reproduces")

    # both absent
    resp = hub.client.get("/api/findings")
    assert resp.json()["findings"] == []
    resp = hub.client.get("/api/findings", params={"include_gone": True})
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1"}

    # scope only
    resp = hub.client.get("/api/findings", params={"scope": "blizzard"})
    assert resp.json()["findings"] == []
    resp = hub.client.get("/api/findings", params={"scope": "blizzard", "include_gone": True})
    assert {row["finding_id"] for row in resp.json()["findings"]} == {"fin_1"}


def test_get_renders_one_finding(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    FindingStore(hub_store_connections(hub.engine)).add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced="a1b2c3d",
        at=_NOW,
    )

    resp = hub.client.get("/api/findings/fin_1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["class"] == "stale-docstring"
    assert body["locus"] == "a.py:1"
    assert body["introduced"] == "a1b2c3d"
    assert body["live"] is True
    assert body["observed_count"] == 0


def test_get_renders_the_whole_fact_chain_oldest_first_for_an_add_only_finding(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    FindingStore(hub_store_connections(hub.engine)).add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )

    resp = hub.client.get("/api/findings/fin_1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [f["kind"] for f in body["facts"]] == ["add"]
    assert body["facts"][0]["note"] is None


def test_get_renders_an_exit_fact_followed_by_a_reopen_oldest_first(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    store = FindingStore(hub_store_connections(hub.engine))
    store.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    seed_fact(
        hub_store_connections(hub.engine),
        "fin_1",
        kind="wont-fix",
        at=_NOW.replace(hour=13),
        note="meh",
        actor="pgross",
    )
    seed_fact(
        hub_store_connections(hub.engine),
        "fin_1",
        kind="reopened",
        at=_NOW.replace(hour=14),
        note="regressed",
        actor="pgross",
    )

    resp = hub.client.get("/api/findings/fin_1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [f["kind"] for f in body["facts"]] == ["add", "wont-fix", "reopened"]
    assert body["facts"][1]["note"] == "meh"
    assert body["facts"][2]["note"] == "regressed"


def test_get_renders_a_finding_whose_newest_fact_carries_no_note(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    store = FindingStore(hub_store_connections(hub.engine))
    store.add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )
    seed_fact(hub_store_connections(hub.engine), "fin_1", kind="observed", at=_NOW.replace(hour=13))

    resp = hub.client.get("/api/findings/fin_1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [f["kind"] for f in body["facts"]] == ["add", "observed"]
    assert body["facts"][-1]["note"] is None
    assert body["note"] is None


def test_list_read_carries_no_facts_key(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    project = default_project(hub.engine)
    _seed_scope(hub, "blizzard")
    FindingStore(hub_store_connections(hub.engine)).add(
        "fin_1",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="stale-docstring",
        locus="a.py:1",
        summary="s1",
        introduced=None,
        at=_NOW,
    )

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard"})

    assert resp.status_code == 200, resp.text
    assert "facts" not in resp.json()["findings"][0]


def _seed_paging_fixture(hub: HubHarness) -> None:
    """`fin_1`..`fin_8` under one routine/scope, `fin_2`/`fin_5`/`fin_6` interleaved-gone
    so a small SQL window can land entirely on gone rows, exercising `list_page`'s top-up."""
    _seed_scope(hub, "blizzard")
    store = FindingStore(hub_store_connections(hub.engine))
    gone_ids = {"fin_2", "fin_5", "fin_6"}
    for i in range(1, 9):
        finding_id = f"fin_{i}"
        store.add(
            finding_id,
            project_id=default_project(hub.engine),
            routine_name="nightly",
            scope_slug="blizzard",
            class_="stale-docstring",
            locus=f"a.py:{i}",
            summary=f"s{i}",
            introduced=None,
            at=_NOW,
        )
        if finding_id in gone_ids:
            seed_fact(hub_store_connections(hub.engine), finding_id, kind="gone", at=_NOW, note="no longer reproduces")


def _page_through(hub: HubHarness, *, params: dict[str, str | int], pages: int) -> list[str]:
    """Follows `next_cursor` from `params` to exhaustion, concatenating each page's
    `finding_id`s; `pages` bounds the loop so a broken cursor fails, not hangs."""
    finding_ids: list[str] = []
    cursor: str | None = None
    for _ in range(pages):
        page_params = dict(params)
        if cursor is not None:
            page_params["cursor"] = cursor
        resp = hub.client.get("/api/findings", params=page_params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        finding_ids.extend(row["finding_id"] for row in body["findings"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert cursor is None, "ran out of `pages` before `next_cursor` went null"
    return finding_ids


def test_list_page_pages_through_interleaved_gone_findings_matching_the_full_order(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_paging_fixture(hub)
    base_params = {"routine": "nightly", "scope": "blizzard"}

    full_live = hub.client.get("/api/findings", params={**base_params, "limit": 1000})
    assert full_live.status_code == 200, full_live.text
    full_live_body = full_live.json()
    expected_live_order = [row["finding_id"] for row in full_live_body["findings"]]
    assert expected_live_order == ["fin_1", "fin_3", "fin_4", "fin_7", "fin_8"]
    assert full_live_body["next_cursor"] is None

    paged_live = _page_through(hub, params={**base_params, "limit": 1}, pages=len(expected_live_order) + 1)
    assert paged_live == expected_live_order

    full_all = hub.client.get("/api/findings", params={**base_params, "include_gone": True, "limit": 1000})
    assert full_all.status_code == 200, full_all.text
    full_all_body = full_all.json()
    expected_all_order = [f"fin_{i}" for i in range(1, 9)]
    assert [row["finding_id"] for row in full_all_body["findings"]] == expected_all_order
    assert full_all_body["next_cursor"] is None

    paged_all = _page_through(
        hub, params={**base_params, "include_gone": True, "limit": 2}, pages=len(expected_all_order) + 1
    )
    assert paged_all == expected_all_order


def test_filtered_descending_pages_and_complete_class_options(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_paging_fixture(hub)
    store = FindingStore(hub_store_connections(hub.engine))
    project = default_project(hub.engine)
    store.add(
        "fin_9",
        project_id=project,
        routine_name="nightly",
        scope_slug="blizzard",
        class_="other",
        locus="b.py:1",
        summary="other",
        introduced=None,
        at=_NOW,
    )
    seed_fact(hub_store_connections(hub.engine), "fin_9", kind="resolved", at=_NOW, note="fixed")
    params = {
        "routine": "nightly",
        "scope": "blizzard",
        "class": "stale-docstring",
        "state": "gone",
        "descending": True,
        "include_gone": True,
        "limit": 1,
    }
    assert _page_through(hub, params=params, pages=4) == ["fin_6", "fin_5", "fin_2"]
    assert _page_through(hub, params={**params, "state": "live"}, pages=6) == [
        "fin_8",
        "fin_7",
        "fin_4",
        "fin_3",
        "fin_1",
    ]
    assert _page_through(hub, params={**params, "class": "other", "state": "resolved"}, pages=2) == ["fin_9"]
    assert hub.client.get("/api/findings/classes", params={"routine": "nightly", "scope": "blizzard"}).json() == [
        "other",
        "stale-docstring",
    ]
    path = f"/api/projects/{project}/findings"
    response = hub.client.get(path, params={**params, "class": "other", "state": "resolved"})
    assert response.status_code == 200, response.text
    assert [f["finding_id"] for f in response.json()["findings"]] == ["fin_9"]
    assert hub.client.get(f"{path}/classes", params={"routine": "nightly", "scope": "blizzard"}).json() == [
        "other",
        "stale-docstring",
    ]
    assert hub.client.get("/api/findings/classes", params={"routine": "not-nightly"}).json() == []
    seed_fact(hub_store_connections(hub.engine), "fin_9", kind="reopened", at=_NOW, note="reproduces")
    assert _page_through(hub, params={**params, "class": "other", "state": "live"}, pages=2) == ["fin_9"]
    assert _page_through(hub, params={**params, "class": "other", "state": "resolved"}, pages=2) == []
    assert hub.client.get("/api/findings", params={**params, "state": "invalid"}).status_code == 422


def test_class_options_and_filtered_pages_stay_inside_the_project(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_scope(hub, "blizzard")
    first = default_project(hub.engine)
    second_response = hub.client.post("/api/projects", json={"slug": "second", "name": "Second"})
    assert second_response.status_code == 201, second_response.text
    second = second_response.json()["project_id"]
    scope_response = hub.client.post("/api/projects/second/scopes", json={"slug": "blizzard"})
    assert scope_response.status_code == 201, scope_response.text
    store = FindingStore(hub_store_connections(hub.engine))
    for project, class_ in ((first, "first-only"), (second, "second-only")):
        store.add(
            f"fin_{class_}",
            project_id=project,
            routine_name="nightly",
            scope_slug="blizzard",
            class_=class_,
            locus="a.py:1",
            summary="finding",
            introduced=None,
            at=_NOW,
        )
    for project, class_ in ((first, "first-only"), (second, "second-only")):
        path = f"/api/projects/{project}/findings"
        assert hub.client.get(f"{path}/classes", params={"routine": "nightly"}).json() == [class_]
        page = hub.client.get(path, params={"routine": "nightly", "class": class_, "state": "live"}).json()
        assert [f["finding_id"] for f in page["findings"]] == [f"fin_{class_}"]


def test_list_over_ceiling_limit_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_scope(hub, "blizzard")

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard", "limit": 1001})

    assert resp.status_code == 422, resp.text


def test_list_zero_limit_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_scope(hub, "blizzard")

    resp = hub.client.get("/api/findings", params={"routine": "nightly", "scope": "blizzard", "limit": 0})

    assert resp.status_code == 422, resp.text


def test_list_a_malformed_cursor_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_scope(hub, "blizzard")

    resp = hub.client.get(
        "/api/findings",
        params={"routine": "nightly", "scope": "blizzard", "cursor": "not-valid-base64!!!"},
    )

    assert resp.status_code == 422, resp.text
    assert "malformed cursor" in resp.json()["detail"]


def test_list_next_cursor_is_non_null_mid_page_and_null_on_the_last_page(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_paging_fixture(hub)
    base_params = {"routine": "nightly", "scope": "blizzard", "include_gone": True}

    first = hub.client.get("/api/findings", params={**base_params, "limit": 3})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert len(first_body["findings"]) == 3
    assert first_body["next_cursor"] is not None

    second = hub.client.get("/api/findings", params={**base_params, "limit": 1000, "cursor": first_body["next_cursor"]})
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["next_cursor"] is None
    assert [row["finding_id"] for row in first_body["findings"]] + [
        row["finding_id"] for row in second_body["findings"]
    ] == [f"fin_{i}" for i in range(1, 9)]


def test_get_unknown_id_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    resp = hub.client.get("/api/findings/fin_ghost")

    assert resp.status_code == 404, resp.text


def _seeded_scopes(hub: HubHarness) -> set[str]:
    with hub.engine.connect() as conn:
        return {row.slug for row in conn.execute(hub_scoped(s.scopes.select()))}


def _seed_finding(hub: HubHarness, finding_id: str, *, scope: str = "blizzard") -> None:
    # `at=hub.clock.now()`, not module `_NOW`: exit-route facts stamp from `hub.clock`, and
    # newest-fact-wins would let a later `_NOW` add outrank a same-instant exit fact.
    if scope not in _seeded_scopes(hub):
        _seed_scope(hub, scope)
    FindingStore(hub_store_connections(hub.engine)).add(
        finding_id,
        project_id=default_project(hub.engine),
        routine_name="nightly",
        scope_slug=scope,
        class_="stale-docstring",
        locus="a.py:1",
        summary="s",
        introduced=None,
        at=hub.clock.now(),
    )


def test_resolve_exits_many_findings_in_one_call_and_reads_back(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")
    _seed_finding(hub, "fin_2")

    resp = hub.client.post("/api/findings/resolve", json={"finding_ids": ["fin_1", "fin_2"], "note": "shipped it"})

    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert {row["finding_id"] for row in rows} == {"fin_1", "fin_2"}
    for row in rows:
        assert row["state"] == "resolved"
        assert row["exit"] == "outflow"
        assert row["live"] is False
        assert row["note"] == "shipped it"

    fetched = hub.client.get("/api/findings/fin_1").json()
    assert fetched["state"] == "resolved"
    assert fetched["exit"] == "outflow"
    assert fetched["note"] == "shipped it"


def test_resolve_with_a_blank_note_is_422(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post("/api/findings/resolve", json={"finding_ids": ["fin_1"], "note": "   "})

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/findings/fin_1").json()["state"] == "live"


def test_resolve_an_unknown_finding_id_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)

    resp = hub.client.post("/api/findings/resolve", json={"finding_ids": ["fin_ghost"], "note": "n"})

    assert resp.status_code == 404, resp.text


def test_confirm_gone_records_gone_confirmed(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post("/api/findings/confirm-gone", json={"finding_ids": ["fin_1"], "note": "checked by hand"})

    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["state"] == "gone-confirmed"


def test_wont_fix_records_wont_fix(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post("/api/findings/wont-fix", json={"finding_ids": ["fin_1"], "note": "accepted risk"})

    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["state"] == "wont-fix"
    assert resp.json()[0]["exit"] == "withdrawn"


def test_not_a_finding_records_not_a_finding(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post("/api/findings/not-a-finding", json={"finding_ids": ["fin_1"], "note": "false positive"})

    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["state"] == "not-a-finding"


def test_supersede_records_superseded_and_names_the_absorbing_finding(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")
    _seed_finding(hub, "fin_2")

    resp = hub.client.post(
        "/api/findings/supersede",
        json={"finding_ids": ["fin_1"], "note": "folded into fin_2", "superseded_by": "fin_2"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["state"] == "superseded"


def test_supersede_an_unknown_absorbing_finding_is_404(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post(
        "/api/findings/supersede",
        json={"finding_ids": ["fin_1"], "note": "n", "superseded_by": "fin_ghost"},
    )

    assert resp.status_code == 404, resp.text
    # Left untouched — the absorbing finding was invalid, so nothing should have exited.
    assert hub.client.get("/api/findings/fin_1").json()["state"] == "live"


def test_supersede_rejects_a_finding_naming_itself_as_the_absorber(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")

    resp = hub.client.post(
        "/api/findings/supersede",
        json={"finding_ids": ["fin_1"], "note": "n", "superseded_by": "fin_1"},
    )

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/findings/fin_1").json()["state"] == "live"


def test_supersede_rejects_a_non_live_absorbing_finding(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")
    _seed_finding(hub, "fin_2")
    hub.client.post("/api/findings/wont-fix", json={"finding_ids": ["fin_2"], "note": "meh"})

    resp = hub.client.post(
        "/api/findings/supersede",
        json={"finding_ids": ["fin_1"], "note": "n", "superseded_by": "fin_2"},
    )

    assert resp.status_code == 422, resp.text
    assert hub.client.get("/api/findings/fin_1").json()["state"] == "live"


def test_reopen_undoes_an_exit_and_restores_liveness(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    _seed_finding(hub, "fin_1")
    hub.client.post("/api/findings/wont-fix", json={"finding_ids": ["fin_1"], "note": "meh"})

    resp = hub.client.post("/api/findings/reopen", json={"finding_ids": ["fin_1"], "note": "regressed"})

    assert resp.status_code == 200, resp.text
    body = resp.json()[0]
    assert body["state"] == "live"
    assert body["exit"] is None
    assert body["live"] is True
    assert body["note"] == "regressed"
