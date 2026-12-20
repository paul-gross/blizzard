"""Which credential a repository or work-source write acts with, decided by value: the credential a door's write
names, the ``github.token`` credential the legacy import names for a secret it carries over, and what a credential
lets a repository's landing policy do.

A door's write names its credential as ``credential``; the secret field it once named one by — ``secret_name`` on a
repository, ``secret`` on a work source — is refused, pointing at ``credential`` (:func:`decide_credential`)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.changes import RecordKind, RecordRef
from winter_fleet.hub.domain.config.credential_bindings import CREDENTIAL_BINDINGS
from winter_fleet.hub.domain.config.credential_naming import CREDENTIAL_FIELD, CredentialUnavailable
from winter_fleet.hub.domain.config.credentials import (
    ConfiguredCredential,
    CredentialDraft,
    CredentialName,
    binding_named,
)
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import ForgeId
from winter_fleet.hub.domain.config.landing_policies import missing_capabilities
from winter_fleet.hub.domain.config.repositories import ConfiguredRepository
from winter_fleet.hub.domain.kernel.slugs import SLUG_MAX, derive_slug
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType

#: The binding a secret carried over by the legacy import is read under: the secret's value is a GitHub token.
TOKEN_BINDING = "github.token"

#: The slug a carried-over credential takes when its secret's name leaves no slug.
_FALLBACK_SLUG = "credential"


class FieldMovedToCredential(ConfigFieldError):
    """A write sent a secret field the credential it acts with now carries."""

    code = "field_moved_to_credential"

    def __init__(self, field: str) -> None:
        super().__init__(field, f"{field} belongs to the credential now; name one as `{CREDENTIAL_FIELD}`")


@domain_model
@dataclass(frozen=True)
class CredentialChoice:
    """What a write says about its credential: ``credential`` names one by id or slug, ``None`` when the write sent an
    explicit ``null``, :data:`UNSET` when the write left it out, and ``named`` is the credential the edge resolved that
    reference to — ``None`` when it names none; ``moved`` is every secret field the write sent, which the credential
    now carries."""

    credential: str | None | UnsetType = UNSET
    named: ConfiguredCredential | None = None
    moved: tuple[str, ...] = ()


def decide_credential(choice: CredentialChoice, *, creating: bool) -> ConfiguredCredential | None:
    """The credential a write acts with: the one ``choice`` names, or ``None`` when an edit names none, leaving the
    record's as stored.

    :class:`FieldMovedToCredential` for a secret field sent, beside ``credential`` or not; :class:`ConfigFieldError` on
    ``credential`` for a create naming none, or an explicit ``null``; :class:`CredentialUnavailable` for a named
    credential unknown or retired."""
    if choice.moved:
        raise FieldMovedToCredential(choice.moved[0])
    if choice.credential is None:
        raise ConfigFieldError(CREDENTIAL_FIELD, "a record needs a credential, so it cannot be cleared")
    if isinstance(choice.credential, str):
        return available_credential(choice.credential, choice.named)
    if creating:
        raise ConfigFieldError(CREDENTIAL_FIELD, f"name the credential the record acts with as `{CREDENTIAL_FIELD}`")
    return None


def available_credential(reference: str, named: ConfiguredCredential | None) -> ConfiguredCredential:
    """``named``, the credential ``reference`` resolved to; :class:`CredentialUnavailable` when it is unknown — ``None``
    — or retired."""
    if named is None or named.retired:
        raise CredentialUnavailable(reference, retired=named is not None)
    return named


def token_authority(secret_name: str) -> str:
    """The authority of the ``github.token`` credential reading ``secret_name``."""
    return CREDENTIAL_BINDINGS[TOKEN_BINDING].authority(secret_name, {})


def new_credential_slug(secret_name: str, taken: Collection[str]) -> str:
    """The slug a credential carried over for ``secret_name`` takes: the secret's name, then ``-2``, ``-3``, … — never
    one of ``taken``, the tenant's current and former credential slugs."""
    base = derive_slug(secret_name, fallback=_FALLBACK_SLUG)
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        suffix = f"-{n}"
        candidate = f"{base[: SLUG_MAX - len(suffix)].rstrip('-')}{suffix}"
    return candidate


def token_credential_draft(forge_id: ForgeId, secret_name: str, *, slug: str) -> CredentialDraft:
    """The ``github.token`` credential reading ``secret_name`` on ``forge_id``: named for its secret, with no declared
    variant."""
    name = secret_name if CredentialName.of(secret_name) is not None else None
    return CredentialDraft(
        slug=slug, name=name, forge_id=forge_id, binding=TOKEN_BINDING, secret_name=secret_name, settings={}
    )


def held_token_credential(
    forge_id: ForgeId, secret_name: str, held: Iterable[ConfiguredCredential]
) -> ConfiguredCredential | None:
    """The credential of ``held`` on ``forge_id`` acting as the ``github.token`` authority of ``secret_name``, retired
    or not, or ``None`` when none does."""
    authority = token_authority(secret_name)
    return next((c for c in held if c.fields.forge_id == forge_id and c.authority == authority), None)


def credential_offers(credential: ConfiguredCredential, kind: frozenset[Capability]) -> frozenset[Capability]:
    """What ``credential`` lets a repository do on a forge whose runtime offers ``kind``: the binding's declared offers
    of its settings, narrowing ``kind``."""
    return binding_named(credential.fields.binding).declared_offers(credential.fields.settings, kind)


class CredentialCapabilityMissing(ConfigFieldError):
    """A credential edit narrows what it offers below the landing policy of enabled repositories acting with it; lists
    each, with the capabilities it would lose."""

    code = "forge_capability_missing"

    def __init__(self, credential: str, referrers: list[RecordRef], missing: Iterable[Capability]) -> None:
        self.credential = credential
        self.referrers = referrers
        self.missing = tuple(sorted(set(missing)))
        names = ", ".join(self.missing)
        held = ", ".join(str(referrer) for referrer in referrers)
        super().__init__("settings", f"credential {credential} would no longer offer {names}, which {held} needs")


def require_referrers_honoured(
    credential: ConfiguredCredential, referrers: Iterable[tuple[ConfiguredRepository, frozenset[Capability]]]
) -> None:
    """:class:`CredentialCapabilityMissing` when ``credential`` does not offer what an enabled repository of
    ``referrers`` — each with what its forge offers it — needs for its landing policy."""
    short: list[RecordRef] = []
    missing: set[Capability] = set()
    for repository, kind in referrers:
        if repository.retired:
            continue
        lacking = missing_capabilities(
            LandingPolicy(repository.fields.landing_policy), credential_offers(credential, kind)
        )
        if lacking:
            short.append(RecordRef(RecordKind.REPOSITORY, repository.repository_id, repository.slug))
            missing.update(lacking)
    if short:
        raise CredentialCapabilityMissing(credential.slug, sorted(short, key=lambda ref: ref.label or ref.key), missing)
