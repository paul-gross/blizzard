"""The names a leased worker's identity travels under, in both spellings.

The runner writes every identity variable under its Winter name and its deprecated Blizzard name, with the same
value; a client reads either and refuses a pair that disagrees. Filters match these enumerated names, never a bare
``WR_`` prefix, which the runner's own settings share. The Blizzard spellings are removed in 0.9."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class IdentityName:
    """One identity variable: its Winter name and the deprecated name it replaces."""

    current: str
    deprecated: str

    @property
    def spellings(self) -> tuple[str, str]:
        return (self.current, self.deprecated)


#: The runner's worker-facing API; its presence marks a leased worker, apart from an operator's ``WR_URL``.
WORKER_URL = IdentityName("WR_WORKER_URL", "BLIZZARD_RUNNER_URL")
LEASE_ID = IdentityName("WR_LEASE_ID", "BLIZZARD_LEASE_ID")
LEASE_TOKEN = IdentityName("WR_LEASE_TOKEN", "BLIZZARD_LEASE_TOKEN")
SESSION_ID = IdentityName("WR_SESSION_ID", "BLIZZARD_SESSION_ID")
CHUNK_ID = IdentityName("WR_CHUNK_ID", "BLIZZARD_CHUNK_ID")
ENV_IDS = IdentityName("WR_ENV_IDS", "BLIZZARD_ENV_IDS")
ENV_WORKDIRS = IdentityName("WR_ENV_WORKDIRS", "BLIZZARD_ENV_WORKDIRS")
TMPDIR = IdentityName("WR_TMPDIR", "BLIZZARD_TMPDIR")
ELICITATION = IdentityName("WR_ELICITATION", "BLIZZARD_ELICITATION")
ASK_CMD = IdentityName("WR_ASK_CMD", "BLIZZARD_RUNNER_ASK_CMD")
TRACEPARENT = IdentityName("WR_TRACEPARENT", "BLIZZARD_TRACEPARENT")

IDENTITY_NAMES: tuple[IdentityName, ...] = (
    WORKER_URL,
    LEASE_ID,
    LEASE_TOKEN,
    SESSION_ID,
    CHUNK_ID,
    ENV_IDS,
    ENV_WORKDIRS,
    TMPDIR,
    ELICITATION,
    ASK_CMD,
    TRACEPARENT,
)

#: Every identity variable in both spellings — the one set every refusal, filter and egress matches.
IDENTITY_VARIABLES: frozenset[str] = frozenset(name for pair in IDENTITY_NAMES for name in pair.spellings)

#: The header a worker presents its lease token in, and the deprecated name a server still accepts.
LEASE_TOKEN_HEADER = IdentityName("X-Winter-Lease-Token", "X-Blizzard-Lease-Token")


class ConflictingIdentity(ValueError):
    """Both spellings of one identity name are present with different values. Names the pair, never a value."""

    def __init__(self, name: IdentityName) -> None:
        super().__init__(f"{name.current} and {name.deprecated} are both set and differ; set only {name.current}")
        self.name = name


def read_identity(environ: Mapping[str, str], name: IdentityName) -> str | None:
    """``name``'s value from whichever spelling is set and non-empty, ``None`` when neither is; both set and different
    raises :class:`ConflictingIdentity`."""
    current = environ.get(name.current) or None
    deprecated = environ.get(name.deprecated) or None
    if current is not None and deprecated is not None and current != deprecated:
        raise ConflictingIdentity(name)
    return current if current is not None else deprecated


def check_identity(environ: Mapping[str, str]) -> None:
    """Raise :class:`ConflictingIdentity` for the first identity name whose two spellings disagree."""
    for name in IDENTITY_NAMES:
        read_identity(environ, name)


def both_spellings(name: IdentityName, value: str) -> dict[str, str]:
    """``value`` under both of ``name``'s spellings, as the runner writes it."""
    return {name.current: value, name.deprecated: value}


__all__ = [
    "ASK_CMD",
    "CHUNK_ID",
    "ELICITATION",
    "ENV_IDS",
    "ENV_WORKDIRS",
    "IDENTITY_NAMES",
    "IDENTITY_VARIABLES",
    "LEASE_ID",
    "LEASE_TOKEN",
    "LEASE_TOKEN_HEADER",
    "SESSION_ID",
    "TMPDIR",
    "TRACEPARENT",
    "WORKER_URL",
    "ConflictingIdentity",
    "IdentityName",
    "both_spellings",
    "check_identity",
    "read_identity",
]
