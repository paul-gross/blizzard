"""Credential bindings and the credential record by value: settings validation, authority, declared offers, and the
new, edit and set-retired verbs (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from winter_fleet.foundation.credential_setting_kind import SettingKind
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.changes import ChangeContext, ChangeOp, Door, FieldChange, RecordKind
from winter_fleet.hub.domain.config.credential_bindings import (
    CREDENTIAL_BINDINGS,
    CredentialSettingsInvalid,
    secret_of_authority,
)
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialBindingImmutable,
    CredentialBindingUnknown,
    CredentialDraft,
    CredentialEdit,
    binding_named,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError, ConfigRevisionConflict
from winter_fleet.hub.domain.config.forges import ForgeId

_AT = datetime(2026, 11, 13, 9, 0, tzinfo=UTC)
_CTX = ChangeContext(actor="ops", door=Door.CLI)
_TOKEN = CREDENTIAL_BINDINGS["github.token"]
_APP = CREDENTIAL_BINDINGS["github.app-installation"]
_DRAFT = CredentialDraft(
    slug="deploy",
    name=None,
    forge_id=ForgeId("frg_github"),
    binding="github.token",
    secret_name="gh",
    settings={"variant": "classic"},
)
_ID = CredentialId("cred_deploy")


def _stored(*, retired: bool = False) -> ConfiguredCredential:
    record, _ = ConfiguredCredential.new(_DRAFT, _TOKEN, _CTX, at=_AT, credential_id=_ID)
    return replace(record, revision=3, retired=retired)


# --- The github.token binding ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "canonical"),
    [
        ({}, {}),
        ({"variant": "classic"}, {"variant": "classic"}),
        ({"variant": "fine-grained"}, {"variant": "fine-grained"}),
    ],
)
def test_a_github_token_takes_a_variant_or_none(settings: dict[str, object], canonical: dict[str, object]) -> None:
    assert _TOKEN.validate(settings) == canonical


@pytest.mark.parametrize(
    ("settings", "field"),
    [
        ({"variant": "app"}, "settings.variant"),
        ({"variant": None}, "settings.variant"),
        ({"scope": "x"}, "settings.scope"),
    ],
)
def test_a_github_token_refuses_any_other_setting_naming_it(settings: dict[str, object], field: str) -> None:
    with pytest.raises(CredentialSettingsInvalid) as caught:
        _TOKEN.validate(settings)
    assert caught.value.field == field
    assert caught.value.code == "credential_settings_invalid"


def test_a_github_token_acts_as_its_secret() -> None:
    assert _TOKEN.authority("gh", {"variant": "fine-grained"}) == "secret/gh"
    assert (_TOKEN.name, _TOKEN.forge_kind, _TOKEN.supplied) == ("github.token", "github", True)


def test_a_github_token_authority_names_its_secret_back() -> None:
    assert secret_of_authority(_TOKEN.authority("gh-token", {})) == "gh-token"


def test_no_other_authority_names_a_secret() -> None:
    assert secret_of_authority(_APP.authority("key", {"app_id": 1, "installation_id": 2})) is None
    assert secret_of_authority(None) is None


def test_every_token_variant_declares_its_forge_s_whole_kind() -> None:
    kind = frozenset(Capability)
    assert _TOKEN.declared_offers({"variant": "fine-grained"}, kind) == kind
    assert _TOKEN.declared_offers({"variant": "classic"}, kind) == kind
    assert _TOKEN.declared_offers({}, kind) == kind


def test_an_unknown_binding_is_refused_naming_it() -> None:
    with pytest.raises(CredentialBindingUnknown, match=r"'github\.app'"):
        binding_named("github.app")
    assert binding_named("github.token") is _TOKEN


# --- The github.app-installation binding -----------------------------------------------------------------------------


def test_a_github_app_installation_takes_both_ids_as_positive_integers() -> None:
    assert _APP.validate({"installation_id": 34, "app_id": 12}) == {"app_id": 12, "installation_id": 34}
    assert _APP.setting_kinds == {
        "app_id": SettingKind.POSITIVE_INTEGER,
        "installation_id": SettingKind.POSITIVE_INTEGER,
    }
    assert _TOKEN.setting_kinds == {"variant": SettingKind.CHOICE}
    assert (_APP.name, _APP.forge_kind, _APP.supplied) == ("github.app-installation", "github", False)


@pytest.mark.parametrize(
    ("settings", "field"),
    [
        ({"app_id": "12", "installation_id": 34}, "settings.app_id"),
        ({"app_id": 12, "installation_id": True}, "settings.installation_id"),
        ({"app_id": 12.0, "installation_id": 34}, "settings.app_id"),
        ({"app_id": 0, "installation_id": 34}, "settings.app_id"),
        ({"app_id": 12, "installation_id": -1}, "settings.installation_id"),
        ({"installation_id": 34}, "settings.app_id"),
        ({"app_id": 12}, "settings.installation_id"),
        ({"app_id": 12, "installation_id": 34, "variant": "classic"}, "settings.variant"),
    ],
)
def test_a_github_app_installation_refuses_a_bad_or_missing_id_naming_it(
    settings: dict[str, object], field: str
) -> None:
    with pytest.raises(CredentialSettingsInvalid) as caught:
        _APP.validate(settings)
    assert caught.value.field == field
    assert caught.value.code == "credential_settings_invalid"


def test_a_github_app_installation_acts_as_its_installation_and_declares_its_kind() -> None:
    kind = frozenset(Capability)
    assert _APP.authority("key", {"app_id": 12, "installation_id": 34}) == "app/12/installation/34"
    assert _APP.declared_offers({"app_id": 12, "installation_id": 34}, kind) == kind


# --- The record ------------------------------------------------------------------------------------------------------


def test_a_new_credential_derives_its_authority_and_logs_every_field_by_id() -> None:
    record, change = ConfiguredCredential.new(_DRAFT, _TOKEN, _CTX, at=_AT)
    assert record.credential_id.startswith("cred_")
    assert (record.slug, record.name, record.authority, record.revision) == ("deploy", "deploy", "secret/gh", 1)
    assert (change.record_kind, change.record_key, change.op, change.revision) == (
        RecordKind.CREDENTIAL,
        record.credential_id,
        ChangeOp.CREATE,
        1,
    )
    assert change.project_id is None
    assert change.diff == (
        FieldChange("slug", None, "deploy"),
        FieldChange("name", None, "deploy"),
        FieldChange("forge", None, "frg_github"),
        FieldChange("binding", None, "github.token"),
        FieldChange("secret", None, "gh"),
        FieldChange("settings", None, {"variant": "classic"}),
    )


def test_a_new_credential_refuses_its_binding_s_settings_and_a_bad_slug() -> None:
    with pytest.raises(CredentialSettingsInvalid):
        ConfiguredCredential.new(replace(_DRAFT, settings={"variant": "x"}), _TOKEN, _CTX, at=_AT)
    with pytest.raises(ConfigFieldError, match="slug"):
        ConfiguredCredential.new(replace(_DRAFT, slug="Not A Slug"), _TOKEN, _CTX, at=_AT)


def test_an_edit_of_the_secret_derives_the_authority_again() -> None:
    decided = _stored().edit(CredentialEdit(secret_name="gh2"), _TOKEN, _CTX, if_match=3, at=_AT)
    assert decided is not None
    edited, change = decided
    assert (edited.fields.secret_name, edited.authority, edited.revision) == ("gh2", "secret/gh2", 4)
    assert (change.op, change.diff) == (ChangeOp.EDIT, (FieldChange("secret", "gh", "gh2"),))


def test_an_edit_that_changes_nothing_writes_nothing() -> None:
    record = _stored()
    unchanged = CredentialEdit(slug="deploy", secret_name="gh", settings={"variant": "classic"})
    assert record.edit(unchanged, _TOKEN, _CTX, if_match=None, at=_AT) is None


@pytest.mark.parametrize(
    ("edit", "field"),
    [(CredentialEdit(forge_id=ForgeId("frg_other")), "forge"), (CredentialEdit(binding="github.token"), "binding")],
)
def test_an_edit_carrying_a_forge_or_binding_is_refused(edit: CredentialEdit, field: str) -> None:
    with pytest.raises(CredentialBindingImmutable) as caught:
        _stored().edit(edit, _TOKEN, _CTX, if_match=None, at=_AT)
    assert (caught.value.field, caught.value.code) == (field, "credential_binding_immutable")


def test_an_edit_checks_the_revision_first_and_refuses_null() -> None:
    with pytest.raises(ConfigRevisionConflict):
        _stored().edit(CredentialEdit(), _TOKEN, _CTX, if_match=2, at=_AT)
    with pytest.raises(ConfigFieldError, match="secret"):
        _stored().edit(CredentialEdit(secret_name=None), _TOKEN, _CTX, if_match=None, at=_AT)


def test_an_edit_of_the_settings_validates_them() -> None:
    with pytest.raises(CredentialSettingsInvalid, match=r"settings\.variant"):
        _stored().edit(CredentialEdit(settings={"variant": "x"}), _TOKEN, _CTX, if_match=None, at=_AT)
    decided = _stored().edit(CredentialEdit(settings={}), _TOKEN, _CTX, if_match=None, at=_AT)
    assert decided is not None
    assert decided[1].diff == (FieldChange("settings", {"variant": "classic"}, {}),)


def test_retire_and_enable_flip_once_and_a_redundant_verb_writes_nothing() -> None:
    record = _stored()
    assert record.set_retired(False, _CTX, if_match=None, at=_AT) is None
    decided = record.set_retired(True, _CTX, if_match=3, at=_AT)
    assert decided is not None
    retired, change = decided
    assert (retired.retired, retired.revision, change.op) == (True, 4, ChangeOp.RETIRE)
    assert change.diff == (FieldChange("retired", False, True),)
    assert retired.set_retired(True, _CTX, if_match=None, at=_AT) is None
    enabled = retired.set_retired(False, _CTX, if_match=None, at=_AT)
    assert enabled is not None and enabled[1].op is ChangeOp.ENABLE
    with pytest.raises(ConfigRevisionConflict):
        record.set_retired(True, _CTX, if_match=1, at=_AT)
