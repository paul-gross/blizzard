"""What a repository or work-source write states of its credential, as the domain reads it
(``bzh:domain-takes-objects``)."""

from __future__ import annotations

from typing import Protocol

from winter_fleet.hub.domain.config.credential_naming import CREDENTIAL_FIELD
from winter_fleet.hub.domain.config.credential_resolution import CredentialChoice
from winter_fleet.hub.domain.config.credentials import IReadCredentialRepository


class _NamesCredential(Protocol):
    @property
    def credential(self) -> str | None: ...

    @property
    def model_fields_set(self) -> set[str]: ...

    @property
    def moved_to_credential(self) -> tuple[str, ...]: ...


def credential_choice(request: _NamesCredential, credentials: IReadCredentialRepository) -> CredentialChoice:
    """``request``'s ``credential`` with the credential it resolves to — no choice when it left the field out, and
    ``None`` when it sent an explicit ``null`` — and every secret field it sent, which the credential now carries."""
    moved = request.moved_to_credential
    if CREDENTIAL_FIELD not in request.model_fields_set:
        return CredentialChoice(moved=moved)
    if request.credential is None:
        return CredentialChoice(credential=None, moved=moved)
    return CredentialChoice(credential=request.credential, named=credentials.resolve(request.credential), moved=moved)
