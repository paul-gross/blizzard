"""The spawn-preamble fingerprint domain value.

A dependency-free leaf, deliberately: this type is named in store-protocol signatures,
and a protocol module should not acquire file I/O just by being imported. *How* the
digests are computed is owned by
:class:`~winter_fleet.runner.harness.preamble.Preamble`."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class PreambleFingerprint:
    """A digest of the two *standing* preamble layers a session was last sent.

    One sha256 per layer, kept independent so a reader can tell *which* layer moved.
    Digests, never a second copy of the text (``canon:one-owner``)."""

    blizzard: str
    workspace: str
