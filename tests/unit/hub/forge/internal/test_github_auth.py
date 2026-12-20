"""The ``github.token`` binding's authorization (unit tier): every row of the effective-variant table, what each
variant offering the forge's whole kind, the header its auth sends, and the boundary refusing a retired credential
or an unknown or retired secret."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.support.github_app import Forges
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.value import SecretValue
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.credentials import CredentialUnavailable, ResolvedCredential
from winter_fleet.hub.domain.config.forges import FORGE_KIND_CAPABILITIES, ForgeId
from winter_fleet.hub.domain.config.secrets import RevealedSecret, SecretName, SecretNotFound, SecretRetired
from winter_fleet.hub.forge.auth import ForgeScope
from winter_fleet.hub.forge.internal.authorizations import ForgeAuthorizations
from winter_fleet.hub.forge.internal.github_auth import InstallationTokens, effective_variant
from winter_fleet.hub.forge.internal.github_grants import TokenVariant

_FINE = "github_pat_11AAAA"
_CLASSIC = "ghp_abcdef"
_LEGACY = "0123456789abcdef0123456789abcdef01234567"
_OTHER = "opaque-token"


@pytest.mark.parametrize(
    ("declared", "token", "variant"),
    [
        # any declaration, a fine-grained prefix: fine-grained
        (None, _FINE, TokenVariant.FINE_GRAINED),
        ("classic", _FINE, TokenVariant.FINE_GRAINED),
        ("fine-grained", _FINE, TokenVariant.FINE_GRAINED),
        # declared fine-grained, any value: fine-grained
        ("fine-grained", _CLASSIC, TokenVariant.FINE_GRAINED),
        ("fine-grained", _OTHER, TokenVariant.FINE_GRAINED),
        # declared classic or undeclared, a classic form: classic
        ("classic", _CLASSIC, TokenVariant.CLASSIC),
        (None, _CLASSIC, TokenVariant.CLASSIC),
        ("classic", _LEGACY, TokenVariant.CLASSIC),
        (None, _LEGACY, TokenVariant.CLASSIC),
        # declared classic, any other value: classic
        ("classic", _OTHER, TokenVariant.CLASSIC),
        # undeclared, any other value: unspecified
        (None, _OTHER, TokenVariant.UNSPECIFIED),
        (None, _LEGACY.upper(), TokenVariant.UNSPECIFIED),
    ],
)
def test_the_effective_variant_follows_the_declaration_and_the_value(
    declared: str | None, token: str, variant: TokenVariant
) -> None:
    assert effective_variant(declared, token) is variant


class _Reader:
    def __init__(self, held: dict[str, str], *, retired: frozenset[str] = frozenset()) -> None:
        self.held = held
        self.retired = retired

    def reveal(self, name: SecretName) -> RevealedSecret:
        if name.value in self.retired:
            raise SecretRetired(name.value)
        if name.value not in self.held:
            raise SecretNotFound(name.value)
        return RevealedSecret(SecretValue(self.held[name.value]), 1)


def _credential(*, secret_name: str = "gh", variant: str | None = None, retired: bool = False) -> ResolvedCredential:
    return ResolvedCredential(
        credential_id=CredentialId("cred_deploy"),
        forge_id=ForgeId("frg_github"),
        binding="github.token",
        secret_name=secret_name,
        settings={} if variant is None else {"variant": variant},
        revision=2,
        authority=f"secret/{secret_name}",
        slug="deploy",
        retired=retired,
    )


_KIND = FORGE_KIND_CAPABILITIES["github"]


def _authorizations(reader: _Reader) -> ForgeAuthorizations:
    """The boundary over ``reader``; a ``github.token`` credential reads no forge and mints nothing."""
    return ForgeAuthorizations(
        secrets=reader, forges=Forges(), tokens=InstallationTokens(clock=FixedClock(datetime(2026, 11, 14, tzinfo=UTC)))
    )


@pytest.mark.parametrize(
    ("token", "variant", "offered"),
    [
        (_FINE, "fine-grained", _KIND),
        (_CLASSIC, "classic", _KIND),
        (_OTHER, "unspecified", _KIND),
    ],
)
def test_an_authorization_carries_its_variant_and_what_that_leaves_offered(
    token: str, variant: str, offered: frozenset[Capability]
) -> None:
    authorizations = _authorizations(_Reader({"gh": token}))

    authorization = authorizations.authorization(_credential(), ForgeScope.LANDING)

    assert (authorization.variant, authorization.offered) == (variant, offered)
    assert (authorization.credential_id, authorization.credential_slug) == ("cred_deploy", "deploy")
    assert (authorization.binding, authorization.authority) == ("github.token", "secret/gh")


@pytest.mark.parametrize(
    ("declared", "token", "contradicted"),
    [
        ("fine-grained", _CLASSIC, True),
        ("fine-grained", _LEGACY, True),
        ("classic", _FINE, True),
        ("fine-grained", _FINE, False),
        ("classic", _CLASSIC, False),
        ("classic", _LEGACY, False),
        ("classic", _OTHER, False),
        ("fine-grained", _OTHER, False),
        (None, _FINE, False),
        (None, _CLASSIC, False),
    ],
)
def test_a_declared_variant_the_tokens_form_disagrees_with_is_contradicted(
    declared: str | None, token: str, contradicted: bool
) -> None:
    authorizations = _authorizations(_Reader({"gh": token}))

    authorization = authorizations.authorization(_credential(variant=declared), ForgeScope.CHECK)

    assert authorization.variant_contradicted is contradicted
    assert authorization.granted_permissions is None
    assert token not in repr(authorization)


def test_the_authorization_holds_no_token_in_its_representation() -> None:
    authorization = _authorizations(_Reader({"gh": _FINE})).authorization(_credential(), ForgeScope.LANDING)

    assert _FINE not in repr(authorization) and "github_pat_" not in repr(authorization)


@pytest.mark.parametrize(
    ("reader", "credential", "reference", "retired"),
    [
        (_Reader({}), _credential(), "secret gh", False),
        (_Reader({"gh": _CLASSIC}, retired=frozenset({"gh"})), _credential(), "secret gh", True),
        (_Reader({"gh": _CLASSIC}), _credential(retired=True), "credential deploy", True),
    ],
    ids=["unknown-secret", "retired-secret", "retired-credential"],
)
def test_an_unavailable_credential_or_secret_builds_no_authorization(
    reader: _Reader, credential: ResolvedCredential, reference: str, retired: bool
) -> None:
    with pytest.raises(CredentialUnavailable) as raised:
        _authorizations(reader).authorization(credential, ForgeScope.LANDING)

    assert (raised.value.reference, raised.value.retired) == (reference, retired)
