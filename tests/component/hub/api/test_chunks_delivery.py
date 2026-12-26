"""List/detail delivery parity and bounded marker reads across a growing fleet."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, event

from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    count_queries,
    create_repositories,
    ensure_fixture_forge,
    fixture_repository,
    ingest,
    stamp,
)
from winter_fleet.hub.domain.chunk.no_code import no_code_marker
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeId
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.projects.links import RepositoryLink
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.forge_record_store import ForgeRecordStore
from winter_fleet.hub.store.internal.project_link_store import ProjectLinkStore

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _marker(conn: Connection, chunk_id: str, name: str, data: str, index: int, node: str = "deliver") -> None:
    conn.execute(
        s.artifacts.insert().values(
            stamp(
                s.artifacts,
                artifact_id=f"art_delivery_{index}",
                chunk_id=chunk_id,
                node_id="nd_delivery",
                node_name=node,
                epoch=1,
                name=name,
                kind="asset",
                data=data,
                produced_at=_NOW,
                seq=index,
            )
        )
    )


def test_delivery_survives_reread_and_partial_multi_repo_land(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    with hub.engine.begin() as conn:
        _marker(
            conn,
            chunk_id,
            "delivery-pr/acme/one",
            '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}',
            1,
        )
        _marker(
            conn,
            chunk_id,
            "delivery-pr/acme/two",
            '{"repo":"acme/two","number":2,"url":"http://forge/acme/two/pull/2"}',
            2,
        )
        _marker(conn, chunk_id, "merged/acme/one", "actual-merge-sha", 3)

    def read() -> tuple[dict[str, Any], dict[str, Any]]:
        page = hub.client.get("/api/chunks").json()["chunks"][0]
        detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
        return page, detail

    for _ in range(2):
        page, detail = read()
        for field in ("open_prs", "closed_prs", "landed_repos", "landed", "awaiting_external_merge"):
            assert page[field] == detail[field], field
        assert [p["repo"] for p in page["open_prs"]] == ["acme/two"]
        assert page["landed_repos"] == [
            {
                "repo": "acme/one",
                "commit_hash": "actual-merge-sha",
                "url": "http://forge/acme/one/commit/actual-merge-sha",
            }
        ]
        assert not page["awaiting_external_merge"]


def _commit(conn: Connection, chunk_id: str, repo: str, index: int, *, origin: str | None = None) -> None:
    conn.execute(
        s.artifacts.insert().values(
            stamp(
                s.artifacts,
                artifact_id=f"art_commit_{index}",
                chunk_id=chunk_id,
                node_id="nd_build",
                node_name="build",
                epoch=1,
                name=repo.rpartition("/")[2],
                kind="git_commit",
                data="feat/x:abc123",
                repo=repo,
                forge=origin if origin is not None else f"http://forge/{repo}.git",
                produced_at=_NOW,
                seq=index,
            )
        )
    )


def test_list_and_detail_serve_one_landing_count_over_the_declared_repos(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    with hub.engine.begin() as conn:
        for index, repo in enumerate(("acme/one", "acme/two", "acme/three"), start=1):
            _commit(conn, chunk_id, repo, index)
        _marker(conn, chunk_id, "merged/acme/one", "sha-1", 10)
        _marker(conn, chunk_id, "merged/acme/two", "sha-2", 11)

    page = hub.client.get("/api/chunks").json()["chunks"][0]
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()

    for view in (page, detail):
        assert (view["landed"], view["landed_count"], view["landing_total"]) == (True, 2, 3)


def test_a_repo_whose_origin_names_no_owner_counts_once_its_record_named_landing_lands(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    with hub.engine.begin() as conn:
        _commit(conn, chunk_id, "backend", 1, origin="file:///srv/backend.git")
        _marker(conn, chunk_id, "merged/acme/backend", "sha-1", 10)

    page = hub.client.get("/api/chunks").json()["chunks"][0]
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()

    for view in (page, detail):
        assert (view["landed_count"], view["landing_total"]) == (1, 1)


def test_a_landing_with_no_pr_links_its_commit_through_the_repository_records_forge_in_list_and_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture repository ``acme/widget`` is linked on the fixture forge; ``acme/unknown`` names no record."""
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    with hub.engine.begin() as conn:
        _marker(conn, chunk_id, "merged/acme/widget", "widget-sha", 1)
        _marker(conn, chunk_id, "merged/acme/unknown", "unknown-sha", 2)

    def urls() -> list[dict[str, str | None]]:
        page = hub.client.get("/api/chunks").json()["chunks"][0]
        detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
        assert page["landed_repos"] == detail["landed_repos"]
        return [{r["repo"]: r["url"]} for r in page["landed_repos"]]

    assert urls() == [{"acme/unknown": None}, {"acme/widget": "http://forge.fixture/acme/widget/commit/widget-sha"}]

    get_many = ForgeRecordStore.get_many

    def moved(
        self: ForgeRecordStore, ids: list[ForgeId], *, transaction: ReadTransaction | None = None
    ) -> dict[ForgeId, ConfiguredForge]:
        return {
            key: replace(forge, fields=replace(forge.fields, web_base="https://code.acme.example"))
            for key, forge in get_many(self, ids, transaction=transaction).items()
        }

    monkeypatch.setattr(ForgeRecordStore, "get_many", moved)
    assert urls()[1] == {"acme/widget": "https://code.acme.example/acme/widget/commit/widget-sha"}

    def _other_kind(
        self: ForgeRecordStore, ids: list[ForgeId], *, transaction: ReadTransaction | None = None
    ) -> dict[ForgeId, ConfiguredForge]:
        return {k: replace(f, kind="other") for k, f in get_many(self, ids, transaction=transaction).items()}

    monkeypatch.setattr(ForgeRecordStore, "get_many", _other_kind)
    assert urls()[1] == {"acme/widget": None}


def test_replacement_pr_is_open_and_previous_pr_is_closed_in_list_and_detail(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    with hub.engine.begin() as conn:
        _marker(
            conn,
            chunk_id,
            "delivery-pr/acme/one/3",
            '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}',
            1,
        )
        _marker(
            conn,
            chunk_id,
            "delivery-pr/acme/one/4",
            '{"repo":"acme/one","number":4,"url":"http://forge/acme/one/pull/4"}',
            2,
        )
    page = hub.client.get("/api/chunks").json()["chunks"][0]
    detail = hub.client.get(f"/api/chunks/{chunk_id}").json()
    for view in (page, detail):
        assert [p["number"] for p in view["open_prs"]] == [4]
        assert [p["number"] for p in view["closed_prs"]] == [3]
        assert not view["awaiting_external_merge"]


def test_delivery_marker_read_only_touches_page_ids_at_two_fleet_sizes(tmp_path: Path) -> None:
    counts: list[int] = []
    for size in (4, 20):
        directory = tmp_path / str(size)
        directory.mkdir()
        hub = build_hub(directory)
        for i in range(size):
            chunk_id = ingest(hub, [{"source": "default", "ref": str(i)}])
            with hub.engine.begin() as conn:
                _marker(conn, chunk_id, "merged/acme/widget", f"sha-{i}", i)
        delivery_params: list[tuple[Any, ...]] = []

        def watch(
            conn: Connection,
            cursor: object,
            statement: str,
            parameters: Sequence[object],
            context: object,
            executemany: bool,
            *,
            observed: list[tuple[Any, ...]] = delivery_params,
        ) -> None:
            if "FROM artifacts" in statement and " LIKE " in statement:
                observed.append(tuple(parameters))

        event.listen(hub.engine, "before_cursor_execute", watch)
        try:
            result: list[dict[str, Any]] = []

            def call(current: HubHarness = hub, rows: list[dict[str, Any]] = result) -> None:
                response = current.client.get("/api/chunks", params={"limit": 2})
                assert response.status_code == 200, response.text
                rows.extend(response.json()["chunks"])

            counts.append(count_queries(hub.engine, call))
        finally:
            event.remove(hub.engine, "before_cursor_execute", watch)
        assert len(result) == 2
        assert len(delivery_params) == 1
        assert sum(value.startswith("ch_") for value in delivery_params[0] if isinstance(value, str)) == 2
        assert len(result[0]["landed_repos"]) == 1
        assert result[0]["landed_repos"][0]["url"].startswith("http://forge.fixture/acme/widget/commit/")
    assert counts[0] == counts[1]


@pytest.mark.parametrize("node", ["deliver", "arbitrary-worker-node"])
def test_no_code_matches_current_resolved_commit_on_list_and_detail(tmp_path: Path, node: str) -> None:
    hub = build_hub(tmp_path)
    create_repositories(
        hub.client, [fixture_repository("one", ensure_fixture_forge(hub.client, "http://forge.example"), owner="acme")]
    )
    record = next(
        r["repository_id"] for r in hub.client.get("/api/repositories").json()["repositories"] if r["slug"] == "one"
    )
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}])
    declaration = {"repo": "acme/one", "record": record, "base_branch": "main", "branch": "feat/x", "commit": "abc"}
    name, data = no_code_marker(declaration)
    with hub.engine.begin() as conn:
        _marker(
            conn,
            chunk_id,
            "delivery-pr/acme/one/1",
            '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}',
            1,
        )
        _marker(conn, chunk_id, name, data, 2, node)
        conn.execute(
            s.artifacts.insert().values(
                stamp(
                    s.artifacts,
                    artifact_id="art_commit",
                    chunk_id=chunk_id,
                    node_id="nd_build",
                    node_name="build",
                    epoch=1,
                    name="one",
                    kind="git_commit",
                    data="feat/x:abc",
                    repo="acme/one",
                    forge=None,
                    produced_at=_NOW,
                    seq=3,
                )
            )
        )

    def views():
        return (hub.client.get("/api/chunks").json()["chunks"][0], hub.client.get(f"/api/chunks/{chunk_id}").json())

    for view in views():
        assert not view["open_prs"]
        assert len(view["closed_prs"]) == 1
        assert not view["landed_repos"]
        assert not view["landed"]
    with hub.engine.begin() as conn:
        conn.execute(
            s.artifacts.insert().values(
                stamp(
                    s.artifacts,
                    artifact_id="art_commit_new",
                    chunk_id=chunk_id,
                    node_id="nd_build",
                    node_name="build",
                    epoch=2,
                    name="one",
                    kind="git_commit",
                    data="feat/x:new",
                    repo="acme/one",
                    forge=None,
                    produced_at=_NOW,
                    seq=4,
                )
            )
        )
    for view in views():
        assert len(view["open_prs"]) == 1
        assert not view["closed_prs"]
        assert not view["landed_repos"]


def test_no_code_declarations_resolve_a_page_in_one_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = build_hub(tmp_path)
    create_repositories(
        hub.client, [fixture_repository("one", ensure_fixture_forge(hub.client, "http://forge.example"), owner="acme")]
    )
    record = next(
        r["repository_id"] for r in hub.client.get("/api/repositories").json()["repositories"] if r["slug"] == "one"
    )
    name, data = no_code_marker(
        {"repo": "acme/one", "record": record, "base_branch": "main", "branch": "feat/x", "commit": "abc"}
    )
    for i in range(3):
        chunk_id = ingest(hub, [{"source": "default", "ref": str(i)}])
        with hub.engine.begin() as conn:
            _marker(conn, chunk_id, name, data, i, "arbitrary-worker-node")
            _marker(
                conn,
                chunk_id,
                "delivery-pr/acme/one/1",
                '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}',
                100 + i,
            )
            conn.execute(
                s.artifacts.insert().values(
                    stamp(
                        s.artifacts,
                        artifact_id=f"art_batch_commit_{i}",
                        chunk_id=chunk_id,
                        node_id="nd_build",
                        node_name="build",
                        epoch=1,
                        name="one",
                        kind="git_commit",
                        data="feat/x:abc",
                        repo="acme/one",
                        forge=None,
                        produced_at=_NOW,
                        seq=10 + i,
                    )
                )
            )
    calls: list[Sequence[ProjectId]] = []
    original = ProjectLinkStore.repositories_of_projects

    def read(
        self: ProjectLinkStore, project_ids: Sequence[ProjectId], *, transaction: ReadTransaction | None = None
    ) -> dict[ProjectId, list[RepositoryLink]]:
        calls.append(project_ids)
        return original(self, project_ids, transaction=transaction)

    monkeypatch.setattr(ProjectLinkStore, "repositories_of_projects", read)
    response = hub.client.get("/api/chunks")
    assert response.status_code == 200
    chunks = response.json()["chunks"]
    assert len(chunks) == 3
    assert all(not chunk["open_prs"] and len(chunk["closed_prs"]) == 1 for chunk in chunks)
    # The page's landed-link rendering and declaration resolution share one read of the projects' links.
    assert len(calls) == 1
