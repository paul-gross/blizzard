"""What a work source's requests are authenticated with — the family's own narrow view of the forge authorization
boundary, so the family never reaches the forge seam itself."""

from __future__ import annotations

from typing import Protocol

import httpx2

from winter_fleet.hub.domain.config.credentials import ResolvedCredential


class IWorkSourceAuthorization(Protocol):
    """What a source acts with: the ``auth`` each of its requests carries, and the ``authority`` it acts as,
    which keys the forge budget it shares with every caller acting as that authority."""

    @property
    def auth(self) -> httpx2.Auth: ...

    @property
    def authority(self) -> str: ...


class IWorkSourceAuthorizations(Protocol):
    """The family's narrow view of the forge authorization boundary, fixed to work-source use."""

    def authorization(self, credential: ResolvedCredential) -> IWorkSourceAuthorization:
        """``credential``'s authorization; :class:`~winter_fleet.hub.domain.config.credentials.CredentialUnavailable`
        when it or its secret is unknown or retired."""
        ...
