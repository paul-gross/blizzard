from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.hashing import Sha256Hex
from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class TokenHash:
    """A fleet bearer token in plaintext — enrollment, route, or lease — and the digest
    it is stored and compared as."""

    plaintext: str

    @property
    def hex(self) -> str:
        return Sha256Hex(self.plaintext).hex
