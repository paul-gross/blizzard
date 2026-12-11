"""Which credential a repository or work-source write acts with, by value: the credential a write names and the secret
field it may no longer send, the four refusals a record earns for the credential it names, an edit that would silently
break the link, the credential the legacy import names for a secret and the slug it takes, and what a credential lets a
landing policy do (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from blizzard.foundation.landing_policy import LandingPolicy
from blizzard.hub.domain.config.capabilities import Capability
from blizzard.hub.domain.config.changes import ChangeContext, ChangeOp, Door, RecordKind, RecordRef
from blizzard.hub.domain.config.credential_bindings import CREDENTIAL_BINDINGS
from blizzard.hub.domain.config.credential_naming import (
    CredentialBindingUnsupported,
    CredentialConflict,
    CredentialForgeMismatch,
    CredentialId,
    CredentialUnavailable,
    credential_lock,
)
from blizzard.hub.domain.config.credential_resolution import (
    CredentialCapabilityMissing,
    CredentialChoice,
    FieldMovedToCredential,
    credential_offers,
    decide_credential,
    held_token_credential,
    new_credential_slug,
    require_referrers_honoured,
    token_authority,
    token_credential_draft,
)
from blizzard.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialDraft,
)
from blizzard.hub.domain.config.errors import ConfigFieldError
from blizzard.hub.domain.config.forges import ConfiguredForge, ForgeFields, ForgeId, forge_lock
from blizzard.hub.domain.config.landing_policies import POLICY_CAPABILITIES
from blizzard.hub.domain.config.references import (
    NamedFacts,
    require_binding_usable,
    require_repository_references,
    require_work_source_references,
)
from blizzard.hub.domain.config.repositories import (
    ConfiguredRepository,
    RepositoryEdit,
    RepositoryFields,
    RepositoryId,
)
from blizzard.hub.domain.config.secrets import SecretMetadata, secret_lock
from blizzard.hub.domain.config.work_sources import (
    ConfiguredWorkSource,
    WorkSourceEdit,
    WorkSourceFields,
    WorkSourceId,
)
from blizzard.hub.domain.kernel.slugs import SLUG_MAX

_AT = datetime(2026, 11, 13, 9, 0, tzinfo=UTC)
_CTX = ChangeContext(actor="ops", door=Door.API)
_GHE, _OTHER = ForgeId("frg_ghe"), ForgeId("frg_other")
_ID = CredentialId("cred_deploy")


def _credential(
    *, secret: str = "gh", forge: ForgeId = _GHE, retired: bool = False, **settings: object
) -> ConfiguredCredential:
    draft = CredentialDraft("deploy", None, forge, "github.token", secret, settings)
    record = ConfiguredCredential.new(draft, CREDENTIAL_BINDINGS["github.token"], _CTX, at=_AT, credential_id=_ID)[0]
    return replace(record, retired=retired)


_CRED = _credential()


def _repository(
    *, credential: CredentialId | None = _ID, secret: str = "gh", retired: bool = False
) -> ConfiguredRepository:
    return ConfiguredRepository(
        repository_id=RepositoryId("repo_demo"),
        slug="demo",
        name="demo",
        fields=RepositoryFields(
            forge_id=_GHE, owner="acme", repo="demo", base_branch="main", secret_name=secret, credential_id=credential
        ),
        revision=2,
        created_at=_AT,
        created_by="op",
        retired=retired,
    )


def _source(*, credential: CredentialId | None = _ID, secret: str | None = "gh") -> ConfiguredWorkSource:
    return ConfiguredWorkSource(
        work_source_id=WorkSourceId("wsrc_demo"),
        slug="demo",
        name="demo",
        fields=WorkSourceFields(
            provider="github",
            locator="acme/demo",
            forge_id=_GHE,
            annotate=False,
            secret=secret,
            credential_id=credential,
        ),
        revision=2,
        created_at=_AT,
        created_by="op",
    )


_FORGE = ConfiguredForge(
    forge_id=_GHE,
    slug="ghe",
    name="ghe",
    kind="github",
    fields=ForgeFields("https://ghe.example/api", None),
    revision=1,
    created_at=_AT,
    created_by="op",
)
_SECRET = SecretMetadata("gh", 1, _AT, "op", _AT, retired=False)


def _facts(*credentials: ConfiguredCredential) -> NamedFacts:
    return NamedFacts(
        forges={_GHE: _FORGE},
        secrets={"gh": _SECRET},
        credentials={credential.credential_id: credential for credential in credentials},
    )


# --- The credential a write names -------------------------------------------------------------------------------------


_NAMED = CredentialChoice(credential="deploy", named=_CRED)


def test_a_named_credential_is_used_on_a_create_and_an_edit() -> None:
    assert decide_credential(_NAMED, creating=True) is _CRED
    assert decide_credential(_NAMED, creating=False) is _CRED


def test_naming_none_leaves_an_edit_alone_and_refuses_a_create_at_credential() -> None:
    assert decide_credential(CredentialChoice(), creating=False) is None
    with pytest.raises(ConfigFieldError) as caught:
        decide_credential(CredentialChoice(), creating=True)
    assert (caught.value.code, caught.value.field) == ("value_error", "credential")


@pytest.mark.parametrize("creating", [True, False], ids=["create", "edit"])
def test_an_explicit_null_is_refused_naming_credential(creating: bool) -> None:
    with pytest.raises(ConfigFieldError) as caught:
        decide_credential(CredentialChoice(credential=None), creating=creating)
    assert (caught.value.code, caught.value.field) == ("value_error", "credential")


@pytest.mark.parametrize("choice", [CredentialChoice(), _NAMED, CredentialChoice(credential=None)])
@pytest.mark.parametrize("field", ["secret_name", "secret"])
def test_a_secret_field_is_refused_at_itself_naming_credential_alone_or_beside_one(
    choice: CredentialChoice, field: str
) -> None:
    with pytest.raises(FieldMovedToCredential) as caught:
        decide_credential(replace(choice, moved=(field,)), creating=False)
    assert (caught.value.code, caught.value.field) == ("field_moved_to_credential", field)
    assert "`credential`" in caught.value.message


@pytest.mark.parametrize(
    ("named", "retired"), [(None, False), (_credential(retired=True), True)], ids=["unknown", "retired"]
)
def test_a_credential_unknown_or_retired_is_unavailable(named: ConfiguredCredential | None, retired: bool) -> None:
    with pytest.raises(CredentialUnavailable) as caught:
        decide_credential(CredentialChoice(credential="deploy", named=named), creating=True)
    assert (caught.value.code, caught.value.field, caught.value.retired) == (
        "credential_unavailable",
        "credential",
        retired,
    )


# --- The credential the legacy import names --------------------------------------------------------------------------


def test_a_carried_over_secret_names_a_github_token_credential_named_for_it() -> None:
    assert token_authority("gh") == "secret/gh"
    assert token_credential_draft(_GHE, "gh", slug="gh-2") == CredentialDraft(
        "gh-2", "gh", _GHE, "github.token", "gh", {}
    )


def test_the_held_credential_acting_as_a_secret_s_authority_on_its_forge_is_found_retired_or_not() -> None:
    retired = _credential(retired=True)
    elsewhere = _credential(forge=_OTHER)
    other_secret = _credential(secret="other")

    assert held_token_credential(_GHE, "gh", [elsewhere, other_secret, retired]) is retired
    assert held_token_credential(_GHE, "gh", [elsewhere, other_secret]) is None


# --- The slug rule ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("secret", "taken", "slug"),
    [
        ("gh", set[str](), "gh"),
        ("gh", {"gh"}, "gh-2"),
        ("gh", {"gh", "gh-2"}, "gh-3"),
        ("gh", {"gh-2"}, "gh"),
        ("-gh--token-", set[str](), "gh-token"),
        ("---", set[str](), "credential"),
    ],
)
def test_a_carried_over_credential_takes_its_secret_s_name_then_the_next_free_suffix(
    secret: str, taken: set[str], slug: str
) -> None:
    assert new_credential_slug(secret, taken) == slug


def test_a_suffixed_slug_stays_within_the_slug_length() -> None:
    long = "a" * SLUG_MAX
    slug = new_credential_slug(long, {long})
    assert (len(slug), slug.endswith("-2")) == (SLUG_MAX, True)


# --- The referrer refusals -------------------------------------------------------------------------------------------


def test_a_record_naming_a_usable_credential_on_its_forge_and_secret_is_not_refused() -> None:
    require_repository_references(_repository(), ChangeOp.EDIT, _facts(_CRED))
    require_work_source_references(_source(), ChangeOp.EDIT, _facts(_CRED))
    require_repository_references(_repository(credential=None), ChangeOp.EDIT, _facts())


def test_a_record_naming_an_unknown_credential_is_unavailable() -> None:
    with pytest.raises(CredentialUnavailable, match="credential cred_deploy is unknown"):
        require_repository_references(_repository(), ChangeOp.CREATE, _facts())


def test_an_enabled_record_naming_a_retired_credential_is_unavailable_and_a_retired_one_keeps_it() -> None:
    retired = _credential(retired=True)
    with pytest.raises(CredentialUnavailable, match="credential deploy is retired"):
        require_work_source_references(_source(), ChangeOp.EDIT, _facts(retired))
    require_repository_references(_repository(retired=True), ChangeOp.EDIT, _facts(retired))
    with pytest.raises(CredentialUnavailable):
        require_repository_references(_repository(retired=True), ChangeOp.ENABLE, _facts(retired))


def test_a_record_naming_a_credential_of_another_forge_is_a_forge_mismatch() -> None:
    with pytest.raises(CredentialForgeMismatch) as caught:
        require_repository_references(_repository(), ChangeOp.EDIT, _facts(_credential(forge=_OTHER)))
    assert caught.value.code == "credential_forge_mismatch"


def test_a_record_whose_secret_is_not_its_credential_s_conflicts() -> None:
    with pytest.raises(CredentialConflict, match="reads secret gh2, not gh"):
        require_repository_references(_repository(), ChangeOp.EDIT, _facts(_credential(secret="gh2")))
    with pytest.raises(CredentialConflict):
        require_work_source_references(_source(secret=None), ChangeOp.EDIT, _facts(_CRED))


def test_a_provider_acts_only_with_the_bindings_its_table_lists() -> None:
    require_binding_usable("github", _CRED)
    require_binding_usable("github", replace(_CRED, fields=replace(_CRED.fields, binding="github.app-installation")))
    with pytest.raises(CredentialBindingUnsupported) as caught:
        require_binding_usable("github", _CRED, usable={"github": frozenset({"github.app-installation"})})
    assert caught.value.code == "credential_binding_unsupported"
    with pytest.raises(CredentialBindingUnsupported):
        require_binding_usable("gitlab", _CRED)


def test_a_retire_names_nothing_and_is_never_refused_for_its_credential() -> None:
    require_repository_references(_repository(), ChangeOp.RETIRE, _facts())


# --- An edit can't silently break the link ---------------------------------------------------------------------------


def test_an_edit_moving_a_linked_record_s_forge_without_naming_a_credential_is_a_forge_mismatch() -> None:
    with pytest.raises(CredentialForgeMismatch):
        _repository().edit(RepositoryEdit(forge_id=_OTHER), _CTX, if_match=None, at=_AT)
    with pytest.raises(CredentialForgeMismatch):
        _source().edit(WorkSourceEdit(forge_id=_OTHER), _CTX, if_match=None, at=_AT)


def test_an_edit_moving_a_linked_record_s_secret_without_naming_a_credential_conflicts() -> None:
    with pytest.raises(CredentialConflict) as caught:
        _repository().edit(RepositoryEdit(secret_name="gh2"), _CTX, if_match=None, at=_AT)
    assert caught.value.field == "secret_name"
    with pytest.raises(CredentialConflict):
        _source().edit(WorkSourceEdit(secret=None), _CTX, if_match=None, at=_AT)


def test_an_edit_naming_a_credential_or_of_an_unlinked_record_moves_freely() -> None:
    moved = _repository().edit(
        RepositoryEdit(secret_name="gh2", credential_id=CredentialId("cred_other")), _CTX, if_match=None, at=_AT
    )
    assert moved is not None
    assert [(change.field, change.old, change.new) for change in moved[1].diff] == [
        ("secret_name", "gh", "gh2"),
        ("credential", "cred_deploy", "cred_other"),
    ]
    assert _repository(credential=None).edit(RepositoryEdit(secret_name="gh2"), _CTX, if_match=None, at=_AT)


def test_an_edit_never_unlinks_a_repository_from_its_credential() -> None:
    with pytest.raises(ConfigFieldError, match="must not be null") as caught:
        _repository().edit(RepositoryEdit(credential_id=None), _CTX, if_match=None, at=_AT)
    assert caught.value.field == "credential"


def test_a_record_naming_a_credential_declares_its_lock() -> None:
    assert _repository().locks() == [forge_lock(_GHE), secret_lock("gh"), credential_lock(_ID)]
    assert _source().locks() == [forge_lock(_GHE), secret_lock("gh"), credential_lock(_ID)]
    assert _repository(credential=None).locks() == [forge_lock(_GHE), secret_lock("gh")]


# --- What a credential lets a landing policy do ----------------------------------------------------------------------

_KIND = frozenset(Capability)


def test_every_token_variant_offers_its_forge_s_kind() -> None:
    assert credential_offers(_credential(variant="classic"), _KIND) == _KIND
    assert credential_offers(_CRED, _KIND) == _KIND
    assert credential_offers(_credential(variant="fine-grained"), _KIND) == _KIND


def test_a_fine_grained_token_behind_merge_on_checks_is_honoured() -> None:
    repository = _repository()
    assert repository.fields.landing_policy is LandingPolicy.MERGE_ON_CHECKS
    require_referrers_honoured(_credential(variant="fine-grained"), [(repository, _KIND)])


def test_a_credential_behind_a_policy_its_forge_s_kind_cannot_serve_is_refused_naming_the_repository() -> None:
    repository = _repository()
    without_checks = _KIND - {Capability.CHECKS_READ}
    with pytest.raises(CredentialCapabilityMissing) as caught:
        require_referrers_honoured(_credential(variant="classic"), [(repository, without_checks)])
    assert caught.value.code == "forge_capability_missing"
    assert caught.value.referrers == [RecordRef(RecordKind.REPOSITORY, "repo_demo", "demo")]
    assert caught.value.missing == (Capability.CHECKS_READ,)


def test_a_policy_reading_no_checks_or_a_retired_repository_is_honoured_where_the_kind_offers_no_checks() -> None:
    parked = replace(_repository(), fields=replace(_repository().fields, landing_policy=LandingPolicy.PARK))
    assert Capability.CHECKS_READ not in POLICY_CAPABILITIES[LandingPolicy.PARK].requires
    without_checks = _KIND - {Capability.CHECKS_READ}
    require_referrers_honoured(_CRED, [(parked, without_checks), (_repository(retired=True), without_checks)])
