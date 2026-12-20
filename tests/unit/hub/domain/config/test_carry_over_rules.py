"""The carry-over planner's pure decisions — secret naming, repository derivation, skips and refusals (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from winter_fleet.hub.domain.config.carry_over import (
    MIGRATION_CONTEXT,
    CommitCoordinate,
    ExistingConfig,
    ImportOutcome,
    ImportPlan,
    LegacyImportRefused,
    LegacyStart,
    LegacyStartRefused,
    plan_import,
    secret_name_of,
)
from winter_fleet.hub.domain.config.changes import Door, RecordKind
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import ConfiguredCredential, CredentialDraft, binding_named
from winter_fleet.hub.domain.config.forges import ConfiguredForge, ForgeFields, ForgeId
from winter_fleet.hub.domain.config.legacy_keys import LegacyKeys, WorkSourceConfig
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository, RepositoryFields, RepositoryId
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource, WorkSourceFields, WorkSourceId

_AT = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
_NONE = ExistingConfig(secrets=frozenset(), work_sources=(), repositories=())
_FORGE = {"BZ_FORGE_URL": "https://api.github.com", "BZ_FORGE_TOKEN": "forge-tok"}


def _forge(slug: str, api_base: str) -> ConfiguredForge:
    return ConfiguredForge(
        forge_id=ForgeId(f"frg_{slug}"),
        slug=slug,
        name=slug,
        kind="github",
        fields=ForgeFields(api_base, None),
        revision=1,
        created_at=_AT,
        created_by="op",
    )


_GITHUB = _forge("github", "https://api.github.com")
_EXAMPLE = _forge("example", "https://forge.example/api")


def _source(name: str, repo: str, token_env: str = "BZ_SHARED_TOKEN") -> WorkSourceConfig:
    return WorkSourceConfig(name=name, provider="github", repo=repo, token_env=token_env)


def _legacy(*sources: WorkSourceConfig, variables: tuple[str, ...] = ()) -> LegacyKeys:
    return LegacyKeys(config_path=Path("/hub/blizzard-hub.toml"), sources=sources, variables=variables)


def _plan(
    legacy: LegacyKeys,
    values: dict[str, str],
    commits: tuple[CommitCoordinate, ...] = (),
    existing: ExistingConfig = _NONE,
) -> ImportPlan:
    return plan_import(legacy, values, commits, existing, ctx=MIGRATION_CONTEXT, at=_AT)


def _repos(plan: ImportPlan) -> dict[str, RepositoryFields]:
    return {record.name: record.fields for record, _ in plan.repositories}


def test_a_variable_becomes_its_lowercased_hyphenated_secret_name() -> None:
    assert secret_name_of("BZ_FORGE_TOKEN") == "bz-forge-token"


def test_two_sources_naming_one_variable_share_one_secret() -> None:
    plan = _plan(_legacy(_source("a", "acme/a"), _source("b", "acme/b")), {"BZ_SHARED_TOKEN": "tok"})
    assert [secret.name.value for secret in plan.secrets] == ["bz-shared-token"]
    by_id = {credential.credential_id: credential for credential, _ in plan.credentials}
    assert {by_id[record.fields.credential_id].fields.secret_name for record, _ in plan.work_sources} == {
        "bz-shared-token"
    }
    assert {record.fields.locator for record, _ in plan.work_sources} == {"acme/a", "acme/b"}


def test_a_block_s_name_is_the_display_name_and_derives_the_slug() -> None:
    plan = _plan(_legacy(_source("Acme Widgets", "acme/w"), _source("tools", "acme/t")), {"BZ_SHARED_TOKEN": "tok"})
    assert [(record.slug, record.name) for record, _ in plan.work_sources] == [
        ("acme-widgets", "Acme Widgets"),
        ("tools", "tools"),
    ]
    assert [outcome.key for outcome in plan.outcomes if outcome.kind is RecordKind.WORK_SOURCE] == [
        "acme-widgets",
        "tools",
    ]


def test_a_block_whose_slug_would_be_hub_is_refused() -> None:
    with pytest.raises(LegacyImportRefused, match="hub"):
        _plan(_legacy(_source("HUB", "acme/h")), {"BZ_SHARED_TOKEN": "tok"})


def test_every_change_is_the_migration_door_and_actor() -> None:
    plan = _plan(_legacy(_source("a", "acme/a")), {"BZ_SHARED_TOKEN": "tok", **_FORGE}, (CommitCoordinate(None, "w"),))
    changes = [s.change for s in plan.secrets] + [c for _, c in plan.work_sources] + [c for _, c in plan.repositories]
    changes += [c for _, c in plan.credentials]
    assert {(change.actor, change.door) for change in changes} == {("migration", Door.MIGRATION)}
    assert plan.fact.actor == "migration"


def test_an_owned_origin_supplies_the_owner() -> None:
    plan = _plan(_legacy(), _FORGE, (CommitCoordinate("https://github.com/acme/widget.git", "widget"),))
    assert _repos(plan)["widget"].owner == "acme"


def test_a_bare_origin_falls_back_to_bz_forge_owner_then_blizzard() -> None:
    bare = (CommitCoordinate(None, "widget"),)
    assert _repos(_plan(_legacy(), {**_FORGE, "BZ_FORGE_OWNER": "ops"}, bare))["widget"].owner == "ops"
    assert _repos(_plan(_legacy(), _FORGE, bare))["widget"].owner == "blizzard"


def test_a_repository_takes_the_forge_url_base_branch_and_forge_token_secret() -> None:
    plan = _plan(_legacy(), _FORGE, (CommitCoordinate(None, "widget"),))
    [(forge, change)] = plan.forges
    [(credential, _)] = plan.credentials
    assert (forge.slug, forge.fields.api_base, change.actor) == ("github", "https://api.github.com", "migration")
    assert _repos(plan)["widget"] == RepositoryFields(
        forge_id=forge.forge_id,
        owner="blizzard",
        repo="widget",
        base_branch="main",
        credential_id=credential.credential_id,
    )
    assert [secret.name.value for secret in plan.secrets] == ["bz-forge-token"]
    with_branch = _plan(_legacy(), {**_FORGE, "BZ_FORGE_BASE_BRANCH": "trunk"}, (CommitCoordinate(None, "widget"),))
    assert _repos(with_branch)["widget"].base_branch == "trunk"


def test_a_forge_url_spelled_otherwise_resolves_to_the_forge_holding_its_origin() -> None:
    existing = ExistingConfig(secrets=frozenset(), work_sources=(), repositories=(), forges=(_GITHUB,))
    values = {"BZ_FORGE_URL": "HTTPS://API.github.com/", "BZ_FORGE_TOKEN": "t"}
    plan = _plan(
        _legacy(_source("a", "acme/a")),
        {**values, "BZ_SHARED_TOKEN": "s"},
        (CommitCoordinate(None, "widget"),),
        existing,
    )
    assert plan.forges == ()
    assert _repos(plan)["widget"].forge_id == _GITHUB.forge_id
    assert [source.fields.forge_id for source, _ in plan.work_sources] == [_GITHUB.forge_id]


def test_two_artifacts_on_one_coordinate_collapse_to_one_repository() -> None:
    commits = (
        CommitCoordinate("https://github.com/blizzard/widget.git", "widget"),
        CommitCoordinate(None, "widget"),
    )
    assert list(_repos(_plan(_legacy(), _FORGE, commits))) == ["widget"]


def test_coordinates_sharing_a_bare_name_each_take_owner_dash_repo() -> None:
    commits = (
        CommitCoordinate("https://github.com/acme/widget.git", "widget"),
        CommitCoordinate("git@github.com:ops/widget.git", "widget"),
        CommitCoordinate(None, "gadget"),
    )
    assert sorted(_repos(_plan(_legacy(), _FORGE, commits))) == ["acme-widget", "gadget", "ops-widget"]


def test_records_the_store_already_holds_are_skipped() -> None:
    held_source = ConfiguredWorkSource(
        work_source_id=WorkSourceId("wsrc_other"),
        slug="other",
        name="other",
        fields=WorkSourceFields(
            provider="github",
            locator="acme/a",
            forge_id=_GITHUB.forge_id,
            annotate=False,
            credential_id=CredentialId("cred_x"),
        ),
        revision=1,
        created_at=_AT,
        created_by="op",
        retired=True,
    )
    held_repo = ConfiguredRepository(
        repository_id=RepositoryId("repo_mine"),
        slug="mine",
        name="mine",
        fields=RepositoryFields(
            _GITHUB.forge_id, "blizzard", "widget", "main", allow_no_ci=True, credential_id=CredentialId("cred_x")
        ),
        revision=1,
        created_at=_AT,
        created_by="op",
    )
    existing = ExistingConfig(
        secrets=frozenset({"bz-shared-token"}),
        work_sources=(held_source,),
        repositories=(held_repo,),
        forges=(_GITHUB,),
    )
    values = {"BZ_FORGE_URL": "https://api.github.com"}
    plan = _plan(_legacy(_source("a", "acme/a")), values, (CommitCoordinate(None, "widget"),), existing)
    assert held_repo.fields.allow_no_ci is True
    assert plan.secrets == plan.work_sources == plan.repositories == plan.forges == ()
    assert set(plan.outcomes) == {
        ImportOutcome(RecordKind.SECRET, "bz-shared-token", created=False),
        ImportOutcome(RecordKind.WORK_SOURCE, "a", created=False),
        ImportOutcome(RecordKind.REPOSITORY, "mine", created=False),
    }


def test_a_locator_held_on_another_forge_is_imported_on_its_own() -> None:
    elsewhere = ConfiguredWorkSource(
        work_source_id=WorkSourceId("wsrc_other"),
        slug="other",
        name="other",
        fields=WorkSourceFields(
            provider="github",
            locator="acme/a",
            forge_id=_EXAMPLE.forge_id,
            annotate=False,
            credential_id=CredentialId("cred_x"),
        ),
        revision=1,
        created_at=_AT,
        created_by="op",
    )
    existing = ExistingConfig(
        secrets=frozenset(), work_sources=(elsewhere,), repositories=(), forges=(_GITHUB, _EXAMPLE)
    )
    plan = _plan(_legacy(_source("a", "acme/a")), {"BZ_SHARED_TOKEN": "tok"}, existing=existing)
    assert [(record.fields.locator, record.fields.forge_id) for record, _ in plan.work_sources] == [
        ("acme/a", _GITHUB.forge_id)
    ]


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_blank_token_variable_is_refused_naming_it(value: str | None) -> None:
    values = {} if value is None else {"BZ_SHARED_TOKEN": value}
    with pytest.raises(LegacyImportRefused, match="BZ_SHARED_TOKEN"):
        _plan(_legacy(_source("a", "acme/a")), values)


def test_delivered_commits_without_a_forge_url_are_refused_naming_it() -> None:
    with pytest.raises(LegacyImportRefused, match="BZ_FORGE_URL"):
        _plan(_legacy(), {"BZ_FORGE_TOKEN": "t"}, (CommitCoordinate(None, "widget"),))


def _held(owner: str, repo: str, slug: str) -> ConfiguredRepository:
    return ConfiguredRepository(
        repository_id=RepositoryId(f"repo_{slug}"),
        slug=slug,
        name=slug,
        fields=RepositoryFields(_EXAMPLE.forge_id, owner, repo, "main", credential_id=CredentialId("cred_x")),
        revision=1,
        created_at=_AT,
        created_by="op",
    )


def test_without_a_forge_url_commits_whose_repositories_are_all_held_are_skipped() -> None:
    existing = ExistingConfig(
        secrets=frozenset(),
        work_sources=(),
        repositories=(_held("acme", "widget", "w"), _held("blizzard", "gadget", "g")),
    )
    commits = (CommitCoordinate("https://github.com/acme/widget.git", "widget"), CommitCoordinate(None, "gadget"))
    plan = _plan(_legacy(), {}, commits, existing)
    assert plan.repositories == plan.secrets == ()
    assert plan.outcomes == (
        ImportOutcome(RecordKind.REPOSITORY, "w", created=False),
        ImportOutcome(RecordKind.REPOSITORY, "g", created=False),
    )


def test_without_a_forge_url_an_unheld_repository_is_still_refused() -> None:
    existing = ExistingConfig(secrets=frozenset(), work_sources=(), repositories=(_held("acme", "widget", "w"),))
    commits = (CommitCoordinate("https://github.com/acme/widget.git", "widget"), CommitCoordinate(None, "gadget"))
    with pytest.raises(LegacyImportRefused, match="BZ_FORGE_URL"):
        _plan(_legacy(), {"BZ_FORGE_TOKEN": "t"}, commits, existing)


def test_repositories_to_write_without_a_forge_token_are_refused_naming_it() -> None:
    with pytest.raises(LegacyImportRefused, match="BZ_FORGE_TOKEN"):
        _plan(_legacy(), {"BZ_FORGE_URL": "https://api.github.com"}, (CommitCoordinate(None, "widget"),))


def test_a_block_failing_validation_is_refused_naming_it() -> None:
    with pytest.raises(LegacyImportRefused, match='"a"'):
        _plan(_legacy(_source("a", "not-a-locator")), {"BZ_SHARED_TOKEN": "tok"})


def test_the_fact_records_names_never_values() -> None:
    plan = _plan(_legacy(_source("a", "acme/a"), variables=("BZ_SHARED_TOKEN",)), {"BZ_SHARED_TOKEN": "tok"})
    assert plan.fact.read.sources == ("a",)
    assert plan.fact.read.variables == ("BZ_SHARED_TOKEN",)
    assert "tok" not in repr(plan.fact)


def test_legacy_start_refuses_before_an_import_naming_the_command() -> None:
    with pytest.raises(LegacyStartRefused) as refused:
        LegacyStart(recorded=False, keys=_legacy(variables=("BZ_FORGE_URL",))).check()
    assert str(refused.value) == (
        "this hub is still configured by legacy keys — run "
        "`winter-fleet hub config import-legacy --dir /hub`, then remove them and restart"
    )


def test_legacy_start_refuses_after_an_import_naming_each_key_and_where() -> None:
    keys = _legacy(_source("a", "acme/a"), variables=("BZ_FORGE_URL",))
    with pytest.raises(LegacyStartRefused) as refused:
        LegacyStart(recorded=True, keys=keys).check()
    assert str(refused.value) == (
        "the legacy configuration was imported, but these keys remain — remove each, then restart: "
        'blizzard-hub.toml [[work_source]] "a"; environment BZ_FORGE_URL'
    )


@pytest.mark.parametrize("recorded", [True, False])
def test_legacy_start_starts_with_no_legacy_keys(recorded: bool) -> None:
    LegacyStart(recorded=recorded, keys=_legacy()).check()


# --- Credentials ------------------------------------------------------------------------------------------------------


def _credential(slug: str, secret: str, *, retired: bool = False) -> ConfiguredCredential:
    record, _ = ConfiguredCredential.new(
        CredentialDraft(
            slug=slug, name=None, forge_id=_GITHUB.forge_id, binding="github.token", secret_name=secret, settings={}
        ),
        binding_named("github.token"),
        MIGRATION_CONTEXT,
        at=_AT,
    )
    return replace(record, retired=retired)


def test_each_record_names_a_github_token_credential_reading_its_secret_on_its_forge() -> None:
    plan = _plan(
        _legacy(_source("a", "acme/a")), {"BZ_SHARED_TOKEN": "tok", **_FORGE}, (CommitCoordinate(None, "widget"),)
    )

    by_id = {credential.credential_id: credential for credential, _ in plan.credentials}
    [(forge, _)] = plan.forges
    named = [
        *((record.fields.credential_id, "bz-shared-token") for record, _ in plan.work_sources),
        *((record.fields.credential_id, "bz-forge-token") for record, _ in plan.repositories),
    ]
    assert len(named) == 2
    for credential_id, secret in named:
        credential = by_id[credential_id]
        assert (credential.fields.binding, credential.fields.forge_id) == ("github.token", forge.forge_id)
        assert credential.fields.secret_name == secret
    assert sorted(credential.slug for credential in by_id.values()) == ["bz-forge-token", "bz-shared-token"]
    assert {(c.op.value, c.actor, c.door) for _, c in plan.credentials} == {("create", "migration", Door.MIGRATION)}
    assert {o for o in plan.outcomes if o.kind is RecordKind.CREDENTIAL} == {
        ImportOutcome(RecordKind.CREDENTIAL, "bz-forge-token", created=True),
        ImportOutcome(RecordKind.CREDENTIAL, "bz-shared-token", created=True),
    }


def test_records_sharing_a_forge_and_secret_share_one_credential() -> None:
    plan = _plan(_legacy(_source("a", "acme/a"), _source("b", "acme/b")), {"BZ_SHARED_TOKEN": "tok"})

    [(credential, _)] = plan.credentials
    assert {record.fields.credential_id for record, _ in plan.work_sources} == {credential.credential_id}


def test_a_held_credential_acting_as_the_secret_s_authority_is_reused() -> None:
    held = _credential("shared", "bz-shared-token")
    existing = ExistingConfig(
        secrets=frozenset({"bz-shared-token"}), work_sources=(), repositories=(), forges=(_GITHUB,), credentials=(held,)
    )

    plan = _plan(_legacy(_source("a", "acme/a")), {}, existing=existing)

    assert plan.credentials == ()
    assert [record.fields.credential_id for record, _ in plan.work_sources] == [held.credential_id]


def test_a_new_credential_s_slug_steers_clear_of_every_slug_held_or_left() -> None:
    existing = ExistingConfig(
        secrets=frozenset(), work_sources=(), repositories=(), credential_slugs=frozenset({"bz-shared-token"})
    )

    plan = _plan(_legacy(_source("a", "acme/a")), {"BZ_SHARED_TOKEN": "tok"}, existing=existing)

    assert [credential.slug for credential, _ in plan.credentials] == ["bz-shared-token-2"]


def test_a_held_credential_that_is_retired_refuses_the_import_naming_it() -> None:
    held = _credential("shared", "bz-shared-token", retired=True)
    existing = ExistingConfig(
        secrets=frozenset({"bz-shared-token"}), work_sources=(), repositories=(), forges=(_GITHUB,), credentials=(held,)
    )

    with pytest.raises(LegacyImportRefused, match=r"credential shared .* retired"):
        _plan(_legacy(_source("a", "acme/a")), {}, existing=existing)


def test_a_skipped_record_plans_no_credential() -> None:
    held_source = ConfiguredWorkSource(
        work_source_id=WorkSourceId("wsrc_a"),
        slug="a",
        name="a",
        fields=WorkSourceFields(
            provider="github",
            locator="acme/a",
            forge_id=_GITHUB.forge_id,
            annotate=False,
            credential_id=CredentialId("cred_bz-shared-token"),
        ),
        revision=1,
        created_at=_AT,
        created_by="op",
    )
    existing = ExistingConfig(
        secrets=frozenset({"bz-shared-token"}), work_sources=(held_source,), repositories=(), forges=(_GITHUB,)
    )

    assert _plan(_legacy(_source("a", "acme/a")), {}, existing=existing).credentials == ()
