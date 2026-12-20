"""``IReadCredentialRepository.get_by_former_slugs`` and the config apply that calls it (component tier): the plural
matches ``get_by_former_slug`` per slug, drops a slug no credential left, issues no statement for no slugs, stays
correct across a lowered ``BATCH_SIZE``, and costs the same statements at one slug and four; an apply meeting 1 or N
former credential slugs — declared again, or named by a repository — reads them in one statement (`bzh:bulk-reconstitution`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.support.scaffolding import HubHarness, build_hub, capture_statements, count_queries
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.hub.domain.config.credentials import CredentialSlug, IReadCredentialRepository

_FORGE = {"slug": "enterprise", "name": "enterprise", "kind": "github", "api_base": "https://api.enterprise.test"}
_N = 4


def _hub(tmp_path: Path, n: int) -> HubHarness:
    """A hub holding ``n`` credentials ``c{i}`` renamed to ``c{i}-now`` — each leaves slug ``c{i}`` — and ``n`` more,
    ``x{i}``, renamed to ``x{i}-now``."""
    hub = build_hub(tmp_path, repositories=(), link=False)
    assert hub.client.post("/api/forges", json={"slug": "enterprise", "kind": "github", "api_base": _FORGE["api_base"]})
    for prefix in ("c", "x"):
        for i in range(n):
            name = f"{prefix}{i}"
            assert hub.client.post("/api/secrets", json={"name": name, "value": "v"}).status_code == 201
            made = hub.client.post(
                "/api/credentials",
                json={"slug": name, "forge": "enterprise", "binding": "github.token", "secret": name, "settings": {}},
            )
            assert made.status_code == 201, made.text
            renamed = hub.client.patch(f"/api/credentials/{name}", json={"slug": f"{name}-now"})
            assert renamed.status_code == 200, renamed.text
    return hub


def _slug(value: str) -> CredentialSlug:
    return CredentialSlug.parse(value)


def test_get_by_former_slugs_matches_the_singular_and_drops_a_slug_nobody_left(tmp_path: Path) -> None:
    hub = _hub(tmp_path, _N)
    credentials = hub.default_adapter(IReadCredentialRepository)
    left = [_slug(f"c{i}") for i in range(_N)]
    asked = [*left, _slug("never-held"), _slug("c0-now")]

    found = credentials.get_by_former_slugs(asked)

    assert found == {slug: record for slug in left if (record := credentials.get_by_former_slug(slug)) is not None}
    assert set(found) == set(left)
    assert found[left[2]].slug == "c2-now"


def test_get_by_former_slugs_reports_a_retired_credential_retired(tmp_path: Path) -> None:
    hub = _hub(tmp_path, 2)
    credentials = hub.default_adapter(IReadCredentialRepository)
    assert hub.client.post("/api/credentials/c0-now/retire").status_code == 200

    found = credentials.get_by_former_slugs([_slug("c0"), _slug("c1")])

    assert (found[_slug("c0")].retired, found[_slug("c1")].retired) == (True, False)


def test_get_by_former_slugs_issues_no_statement_for_no_slugs(tmp_path: Path) -> None:
    hub = _hub(tmp_path, 1)
    credentials = hub.default_adapter(IReadCredentialRepository)

    assert count_queries(hub.engine, lambda: credentials.get_by_former_slugs([])) == 0
    assert credentials.get_by_former_slugs([]) == {}


def test_get_by_former_slugs_is_flat_across_slug_counts_and_correct_across_a_batch_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _hub(tmp_path, _N)
    credentials = hub.default_adapter(IReadCredentialRepository)
    slugs = [_slug(f"c{i}") for i in range(_N)]
    one = count_queries(hub.engine, lambda: credentials.get_by_former_slugs(slugs[:1]))
    many = count_queries(hub.engine, lambda: credentials.get_by_former_slugs(slugs))
    unbatched = credentials.get_by_former_slugs(slugs)

    monkeypatch.setattr(batching_module, "BATCH_SIZE", 3)

    assert one == many
    assert credentials.get_by_former_slugs(slugs) == unbatched
    batched = count_queries(hub.engine, lambda: credentials.get_by_former_slugs(slugs))
    assert batched == 2 * many


def _document(n: int, *, declared: bool) -> dict[str, Any]:
    """A repository ``r{i}`` naming the old slug ``x{i}`` of a credential the document does not declare — and, when
    ``declared``, each ``c{i}`` declared under its old slug, which the apply refuses after it has read them."""
    credentials: list[dict[str, Any]] = [
        {
            "slug": f"c{i}",
            "name": f"c{i}",
            "forge": "enterprise",
            "binding": "github.token",
            "secret": f"c{i}",
            "settings": {},
        }
        for i in range(n)
    ]
    repositories = [
        {
            "slug": f"r{i}",
            "name": f"r{i}",
            "forge": "enterprise",
            "owner": "acme",
            "repo": f"r{i}",
            "base_branch": "main",
            "credential": f"x{i}",
        }
        for i in range(n)
    ]
    return {
        "version": 3,
        "forges": [_FORGE],
        "credentials": credentials if declared else [],
        "repositories": repositories,
    }


def _former_reads(hub: HubHarness, n: int, *, declared: bool) -> int:
    with capture_statements(hub.engine) as statements:
        applied = hub.client.post("/api/config/apply", params={"dry_run": True}, json=_document(n, declared=declared))
    assert applied.status_code == (422 if declared else 200), applied.text
    return sum("credential_former_slugs" in statement for statement, _ in statements)


@pytest.mark.parametrize("declared", [False, True])
def test_an_apply_meeting_former_credential_slugs_reads_them_in_one_statement(tmp_path: Path, declared: bool) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "many").mkdir()
    one = _former_reads(_hub(tmp_path / "one", 1), 1, declared=declared)
    many = _former_reads(_hub(tmp_path / "many", _N), _N, declared=declared)
    assert one == many == 1


def test_an_apply_naming_former_slugs_names_the_credentials_that_left_them(tmp_path: Path) -> None:
    hub = _hub(tmp_path, _N)
    ids = {c["slug"]: c["credential_id"] for c in hub.client.get("/api/credentials").json()["credentials"]}

    applied = hub.client.post("/api/config/apply", json=_document(_N, declared=False))

    assert applied.status_code == 200, applied.text
    assert {c["slug"]: c["credential_id"] for c in hub.client.get("/api/credentials").json()["credentials"]} == ids
    for i in range(_N):
        assert hub.client.get(f"/api/repositories/r{i}").json()["credential_id"] == ids[f"x{i}-now"]
