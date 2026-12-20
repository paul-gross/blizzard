"""``winter-fleet hub config import-legacy`` against a fixture hub — what it writes, once, and what it refuses
(component tier, migrated sqlite-on-disk)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from click.testing import CliRunner, Result

from tests.support.config_inputs import init_hub, run_hub_verb
from tests.support.scaffolding import (
    OP,
    config_authoring,
    default_project,
    hub_scoped,
    hub_store_connections,
    seed_chunk,
    seed_forge,
    seed_graph,
    seed_project,
    stamp,
)
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential, CredentialDraft
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.secrets import ENV_SECRET_KEY, hub_key_provider, secret_keys_dir
from winter_fleet.hub.store.schema import (
    artifacts,
    config_changes,
    config_import_facts,
    credentials,
    forges,
    project_repository_links,
    project_source_links,
    repositories,
    secret_lifecycle_facts,
    secrets,
    work_sources,
)

_AT = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
_BLOCKS = """
[[work_source]]
name = "blizzard"
provider = "github"
repo = "paul-gross/blizzard"
token_env = "BZ_SHARED_TOKEN"
annotate = true

[[work_source]]
name = "infra"
provider = "github"
repo = "paul-gross/blizzard-infra"
token_env = "BZ_SHARED_TOKEN"
"""
_ENVIRON = {
    "BZ_SHARED_TOKEN": "shared-tok",
    "BZ_FORGE_URL": "https://api.github.com",
    "BZ_FORGE_OWNER": "paul-gross",
    "BZ_FORGE_BASE_BRANCH": "master",
    "BZ_FORGE_TOKEN": "forge-tok",
}
#: An owned origin, a bare origin, and a second artifact on the owned origin's coordinate.
_COMMITS = (
    ("https://github.com/acme/widget.git", "widget"),
    (None, "gadget"),
    ("git@github.com:acme/widget.git", "widget"),
)
_TABLES = (
    forges,
    secrets,
    credentials,
    work_sources,
    repositories,
    config_changes,
    config_import_facts,
    project_source_links,
    project_repository_links,
)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubConfig:
    monkeypatch.delenv(ENV_SECRET_KEY, raising=False)
    config = init_hub(tmp_path / "hub")
    config.config_path.write_text(config.config_path.read_text() + _BLOCKS)
    engine = create_engine_from_url(config.db_url)
    try:
        with engine.begin() as conn:
            seed_graph(conn, "gr_1", at=_AT)
            seed_chunk(conn, "ch_1", graph_id="gr_1", at=_AT)
            for index, (forge, repo) in enumerate(_COMMITS):
                conn.execute(
                    sa.insert(artifacts).values(
                        stamp(
                            artifacts,
                            artifact_id=f"art_{index}",
                            chunk_id="ch_1",
                            node_id="nd_1",
                            node_name="build",
                            epoch=1,
                            name=repo,
                            kind="git_commit",
                            data="main:abc",
                            repo=repo,
                            forge=forge,
                            produced_at=_AT,
                            seq=index,
                        )
                    )
                )
    finally:
        engine.dispose()
    return config


def _import(config: HubConfig, environ: dict[str, str]) -> Result:
    return run_hub_verb(["config", "import-legacy", "--dir", str(config.root)], environ=environ)


def _imported(config: HubConfig, environ: dict[str, str]) -> Result:
    result = _import(config, environ)
    assert result.exit_code == 0, result.output
    return result


def _refused(config: HubConfig, environ: dict[str, str], named: str) -> None:
    result = _import(config, environ)
    assert result.exit_code == 1, result.output
    assert re.search(named, result.output), result.output


def _past_the_default_project(query: sa.Select[tuple[object, ...]]) -> sa.Select[tuple[object, ...]]:
    """``query``, leaving out the ``create`` rows of the store's default project, urgency, and settings, which the
    migration wrote."""
    if query.get_final_froms() == [config_changes]:
        return query.where(config_changes.c.record_kind.not_in(("project", "urgency", "tenant_settings")))
    return query


def _rows(config: HubConfig) -> dict[str, list[dict[str, object]]]:
    engine = create_engine_from_url(config.db_url)
    try:
        store = hub_store_connections(engine)
        with engine.connect() as conn:
            return {
                t.name: [dict(r) for r in conn.execute(_past_the_default_project(store.select(t))).mappings()]
                for t in _TABLES
            }
    finally:
        engine.dispose()


def test_the_import_writes_the_expected_records_change_rows_and_one_fact(hub: HubConfig) -> None:
    result = _imported(hub, _ENVIRON)

    assert "imported the legacy configuration" in result.output
    rows = _rows(hub)
    assert sorted(str(r["name"]) for r in rows["secrets"]) == ["bz-forge-token", "bz-shared-token"]
    assert all("tok" not in str(r["ciphertext"]) for r in rows["secrets"])
    secret_of = {r["credential_id"]: r["secret_name"] for r in rows["credentials"]}
    assert {(r["name"], r["locator"], secret_of[r["credential_id"]], r["annotate"]) for r in rows["work_sources"]} == {
        ("blizzard", "paul-gross/blizzard", "bz-shared-token", True),
        ("infra", "paul-gross/blizzard-infra", "bz-shared-token", False),
    }
    api_base = {r["forge_id"]: r["api_base"] for r in rows["forges"]}
    assert {
        (r["slug"], api_base[r["forge_id"]], r["owner"], r["repo"], r["base_branch"], secret_of[r["credential_id"]])
        for r in rows["repositories"]
    } == {
        ("widget", "https://api.github.com", "acme", "widget", "master", "bz-forge-token"),
        ("gadget", "https://api.github.com", "paul-gross", "gadget", "master", "bz-forge-token"),
    }
    assert all(r["allow_no_ci"] is False for r in rows["repositories"])
    ids = {str(r["slug"]): str(r["repository_id"]) for r in rows["repositories"]}
    source_ids = {str(r["slug"]): str(r["work_source_id"]) for r in rows["work_sources"]}
    (forge_id,) = api_base
    reading = {str(r["secret_name"]): r for r in rows["credentials"]}
    assert sorted(reading) == ["bz-forge-token", "bz-shared-token"]
    assert {(r["slug"], r["binding"], r["forge_id"]) for r in reading.values()} == {
        ("bz-forge-token", "github.token", forge_id),
        ("bz-shared-token", "github.token", forge_id),
    }
    assert {r["credential_id"] for r in rows["work_sources"]} == {reading["bz-shared-token"]["credential_id"]}
    assert {r["credential_id"] for r in rows["repositories"]} == {reading["bz-forge-token"]["credential_id"]}
    changes = rows["config_changes"]
    assert len(changes) == 13
    assert [r["op"] for r in changes if r["record_kind"] == "forge"] == ["create"]
    assert sorted(str(r["record_key"]) for r in changes if r["record_kind"] == "credential") == sorted(
        str(r["credential_id"]) for r in reading.values()
    )
    assert {(r["actor"], r["door"], r["op"]) for r in changes} == {("migration", "migration", "create")}
    links = sorted((str(r["record_kind"]), str(r["record_key"])) for r in changes if r["project_id"] is not None)
    assert links == sorted(
        [
            ("project_repository_link", ids["gadget"]),
            ("project_repository_link", ids["widget"]),
            ("project_source_link", source_ids["blizzard"]),
            ("project_source_link", source_ids["infra"]),
        ]
    )
    engine = create_engine_from_url(hub.db_url)
    try:
        project = default_project(engine)
    finally:
        engine.dispose()
    assert {r["project_id"] for r in changes if r["project_id"] is not None} == {project}
    assert sorted(str(r["work_source_id"]) for r in rows["project_source_links"]) == sorted(source_ids.values())
    assert sorted(str(r["repository_id"]) for r in rows["project_repository_links"]) == sorted(ids.values())
    (fact,) = rows["config_import_facts"]
    assert fact["actor"] == "migration"
    read = json.loads(str(fact["read"]))
    assert read["sources"] == ["blizzard", "infra"]
    assert read["variables"] == [
        "BZ_FORGE_URL",
        "BZ_FORGE_OWNER",
        "BZ_FORGE_BASE_BRANCH",
        "BZ_FORGE_TOKEN",
        "BZ_SHARED_TOKEN",
    ]
    assert "tok" not in str(fact["read"])


def test_a_second_run_writes_nothing_and_says_so(hub: HubConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _ENVIRON.items():
        monkeypatch.setenv(name, value)
    runner = CliRunner()

    first = runner.invoke(blizzard, ["hub", "config", "import-legacy", "--dir", str(hub.root)])
    assert first.exit_code == 0, first.output
    assert "created   repository widget" in first.output
    before = _rows(hub)

    second = runner.invoke(blizzard, ["hub", "config", "import-legacy", "--dir", str(hub.root)])

    assert second.exit_code == 0, second.output
    assert "already imported; nothing written" in second.output
    assert _rows(hub) == before


def test_a_record_the_store_already_holds_is_skipped_and_still_referenced(hub: HubConfig) -> None:
    _imported(hub, _ENVIRON)
    engine = create_engine_from_url(hub.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(hub_scoped(sa.delete(config_import_facts)))
    finally:
        engine.dispose()
    before = _rows(hub)

    result = _imported(hub, _ENVIRON)

    assert "imported the legacy configuration" in result.output
    outcomes = [line for line in result.output.splitlines() if line.startswith(("created", "skipped"))]
    assert outcomes and all(line.startswith("skipped") for line in outcomes)
    after = _rows(hub)
    assert {t: rows for t, rows in after.items() if t != "config_import_facts"} == {
        t: rows for t, rows in before.items() if t != "config_import_facts"
    }
    assert len(after["config_import_facts"]) == 1


@pytest.mark.parametrize(
    ("environ", "named"),
    [
        ({**_ENVIRON, "BZ_SHARED_TOKEN": " "}, "BZ_SHARED_TOKEN"),
        ({k: v for k, v in _ENVIRON.items() if k != "BZ_SHARED_TOKEN"}, "BZ_SHARED_TOKEN"),
        ({k: v for k, v in _ENVIRON.items() if k != "BZ_FORGE_TOKEN"}, "BZ_FORGE_TOKEN"),
        ({k: v for k, v in _ENVIRON.items() if k != "BZ_FORGE_URL"}, "BZ_FORGE_URL"),
    ],
)
def test_a_refusal_names_the_variable_and_leaves_the_store_untouched(
    hub: HubConfig, environ: dict[str, str], named: str
) -> None:
    before = _rows(hub)

    _refused(hub, environ, named)

    assert _rows(hub) == before


def test_a_tenant_holding_several_projects_is_refused_naming_them(hub: HubConfig) -> None:
    """The import names no project: it links what it creates to the tenant's only one, or writes nothing."""
    engine = create_engine_from_url(hub.db_url)
    try:
        seed_project(engine, "web")
    finally:
        engine.dispose()
    before = _rows(hub)

    _refused(hub, _ENVIRON, "default, web")

    assert _rows(hub) == before


@pytest.mark.parametrize("retired", ["bz-shared-token", "bz-forge-token"])
def test_a_refused_write_rolls_back_every_earlier_write(hub: HubConfig, retired: str) -> None:
    """A credential reading a secret that exists only as retired passes the plan but is refused in the
    transaction — after the secrets, the forge and, for the forge token's, the sources' credential were inserted,
    which roll back with it."""
    engine = create_engine_from_url(hub.db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.insert(secrets).values(
                    stamp(
                        secrets,
                        name=retired,
                        ciphertext="x",
                        nonce="x",
                        key_id="k",
                        revision=1,
                        replaced_at=_AT,
                        replaced_by="op",
                        created_at=_AT,
                    )
                )
            )
            conn.execute(
                sa.insert(secret_lifecycle_facts).values(
                    stamp(secret_lifecycle_facts, name=retired, retired=True, set_at=_AT, set_by="op")
                )
            )
    finally:
        engine.dispose()
    before = _rows(hub)

    _refused(hub, _ENVIRON, "retired")

    assert _rows(hub) == before


def _held_credential(config: HubConfig, slug: str, secret: str) -> ConfiguredCredential:
    """Create the forge token's ``github.token`` credential on the github forge as an operator would, by ``slug``."""
    engine = create_engine_from_url(config.db_url)
    try:
        authoring = config_authoring(engine, keys=hub_key_provider({}, data_dir=config.data_dir), clock=FixedClock(_AT))
        authoring.create_secret(SecretName.parse(secret), "held-tok", OP)
        forge_id = seed_forge(engine, "https://api.github.com")
        draft = CredentialDraft(
            slug=slug, name=None, forge_id=forge_id, binding="github.token", secret_name=secret, settings={}
        )
        return authoring.create_credential(draft, OP)
    finally:
        engine.dispose()


def test_a_held_credential_acting_as_the_secret_s_authority_is_reused(hub: HubConfig) -> None:
    held = _held_credential(hub, "forge-bot", "bz-forge-token")

    result = _imported(hub, _ENVIRON)

    assert "created   credential bz-shared-token" in result.output
    rows = _rows(hub)
    assert sorted(str(r["slug"]) for r in rows["credentials"]) == ["bz-shared-token", "forge-bot"]
    assert {r["credential_id"] for r in rows["repositories"]} == {held.credential_id}


def test_a_held_credential_that_is_retired_refuses_the_import_naming_it(hub: HubConfig) -> None:
    held = _held_credential(hub, "forge-bot", "bz-forge-token")
    engine = create_engine_from_url(hub.db_url)
    try:
        authoring = config_authoring(engine, keys=hub_key_provider({}, data_dir=hub.data_dir), clock=FixedClock(_AT))
        authoring.retire_credential(held, OP)
    finally:
        engine.dispose()
    before = _rows(hub)

    _refused(hub, _ENVIRON, "credential forge-bot .* retired")

    assert _rows(hub) == before


def test_no_legacy_keys_writes_nothing_not_even_a_fact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_SECRET_KEY, raising=False)
    config = init_hub(tmp_path / "fresh")

    result = _imported(config, {})

    assert result.output == "no legacy configuration keys present; nothing written\n"
    assert all(not rows for rows in _rows(config).values())


def test_a_missing_hub_key_refuses_without_minting_one(hub: HubConfig) -> None:
    keys = secret_keys_dir(hub.data_dir)
    for path in keys.iterdir():
        path.unlink()
    before = _rows(hub)

    _refused(hub, _ENVIRON, "winter-fleet hub init")

    assert list(keys.iterdir()) == []
    assert _rows(hub) == before
