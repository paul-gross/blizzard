"""Each runner's hub bearer token, sealed in the host store under the host's key.

A token is sealed under the name ``runner-hub-token/<runner id>`` at its row's revision, so the seal binds both: a row
moved to another runner, or replayed at another revision, refuses to open. The prefix keeps a runner's hub-token binding
apart from any hub secret's under a shared key. The rules and ports live here; the adapter is
``src/winter_fleet/runner/store/internal/host_hub_token_store.py``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.secrets.sealing import ISecretCipher, SealedSecret, SealedValue, SecretUnreadable
from winter_fleet.foundation.secrets.value import SecretValue
from winter_fleet.runner.transactions import LockedRunnerTransaction

SEALED_NAME_PREFIX = "runner-hub-token/"

#: The revision a runner's first sealed token takes.
FIRST_REVISION = 1


def sealed_name(runner_id: str) -> str:
    """The name a runner's token is sealed under — bound into the seal with the row's revision."""
    return f"{SEALED_NAME_PREFIX}{runner_id}"


def seal_token(
    cipher: ISecretCipher, runner_id: str, token: SecretValue, *, revision: int = FIRST_REVISION
) -> SealedValue:
    """``token`` sealed as the runner's row at ``revision``."""
    return cipher.seal(token, name=sealed_name(runner_id), revision=revision)


def open_token(cipher: ISecretCipher | None, row: SealedHubToken) -> StoredToken:
    """``row`` opened under ``cipher``; unreadable when it does not open, or with no cipher, a host holding no key."""
    if cipher is None:
        return StoredToken.unreadable(row.sealed.key_id, row.revision)
    try:
        value = cipher.open(row.secret())
    except SecretUnreadable as exc:
        return StoredToken.unreadable(exc.key_id, row.revision)
    return StoredToken.opened(value.expose(), row.revision)


class ITokenVerdict(Protocol):
    """A runner's held identity verdict, as far as replacing its token reads it."""

    def token_retired(self) -> bool:
        """Whether the hub last refused the runner's token as retired."""
        ...


def token_set_command(runner_name: str) -> str:
    """The verb that seals a runner's token again, as an operator types it."""
    return f"`winter-fleet runner token set --runner {runner_name}`"


def unreadable_token(key_id: str | None) -> str:
    """Why a runner refuses whose row does not open: the key generation it names."""
    return f"its hub token in the host store does not open under the host's key (generation {key_id})"


def refuse_retired(runner_id: str, verdict: ITokenVerdict | None) -> None:
    """Refuse replacing the token of a runner whose held ``verdict`` is its hub's refusal of it as retired
    (:class:`HubTokenRetired`); a runner holding no verdict is not refused."""
    if verdict is not None and verdict.token_retired():
        raise HubTokenRetired(runner_id)


class HubTokenRetired(Exception):
    """The hub refused the runner's token as retired: a retired runner's token is never replaced."""

    def __init__(self, runner_id: str) -> None:
        super().__init__(f"runner {runner_id} is retired at its hub; its token is not replaced")
        self.runner_id = runner_id


@domain_model
@dataclass(frozen=True)
class SealedHubToken:
    """One runner's stored token row: its seal, the revision the seal binds, and when it was last written."""

    runner_id: str
    revision: int
    sealed: SealedValue
    updated_at: datetime

    def secret(self) -> SealedSecret:
        return SealedSecret(sealed_name(self.runner_id), self.revision, self.sealed)


class StoredTokenState(StrEnum):
    """What a runner's token row holds for the process that reads it."""

    #: The row opens under the host's key.
    OPENED = "opened"
    #: The row exists but does not open under the host's key: the runner refuses until its token is set again.
    UNREADABLE = "unreadable"
    #: The runner holds no row.
    ABSENT = "absent"


@domain_model
@dataclass(frozen=True)
class StoredToken:
    """A runner's stored-token outcome: the opened value and its revision, the key generation a row that does not
    open names, or no row at all."""

    state: StoredTokenState
    value: str = field(default="", repr=False)
    revision: int | None = None
    key_id: str | None = None

    @classmethod
    def opened(cls, value: str, revision: int) -> StoredToken:
        return cls(StoredTokenState.OPENED, value, revision)

    @classmethod
    def unreadable(cls, key_id: str, revision: int) -> StoredToken:
        return cls(StoredTokenState.UNREADABLE, revision=revision, key_id=key_id)

    @classmethod
    def absent(cls) -> StoredToken:
        return cls(StoredTokenState.ABSENT)


class IReadHubTokenRepository(Protocol):
    def sealed(self, runner_id: str) -> SealedHubToken | None:
        """The runner's row; ``None`` when it holds none, as in a store behind the revision that adds the table."""
        ...

    def key_ids(self) -> frozenset[str]:
        """The key generations every runner's row is sealed under; empty for a store behind the revision that adds
        the table."""
        ...

    def held_runner_ids(self) -> frozenset[str]:
        """The runners holding a sealed row; empty for a store behind the revision that adds the table."""
        ...


class IWriteHubTokenRepository(IReadHubTokenRepository, Protocol):
    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: LockedRunnerTransaction | None = None
    ) -> bool:
        """Insert the runner's row at :data:`FIRST_REVISION` unless one exists, in ``transaction`` when given; whether
        it was inserted. An existing row is never overwritten, whether or not it opens."""
        ...

    def replace(self, runner_id: str, seal: Callable[[int], SealedValue], *, at: datetime) -> int:
        """In one transaction, seal at the row's next revision — :data:`FIRST_REVISION` for a runner with no row —
        and write it; the revision written. ``seal`` is local work only, called under the transaction."""
        ...

    def drop(self, runner_id: str) -> bool:
        """Delete the runner's row, for a runner leaving this host's store; whether one went. A store behind the
        revision that adds the table holds none."""
        ...


class IHostTokenKeys(Protocol):
    """The host's key as its sealed tokens use it, resolved once per direction: reading never mints one."""

    def opening(self) -> ISecretCipher | None:
        """The cipher a row opens under; ``None`` on a host that holds no key yet. Never mints."""
        ...

    def sealing(self) -> ISecretCipher:
        """The cipher a seal is made under, minting the host's first generation when it holds none. Raises
        ``ConfigError`` for a malformed key variable, and when ``BZ_HOST_SECRET_KEY`` is set while a generation the
        rows are sealed under, which it does not hold, is in ``data/secret-keys/``. Rows under a generation held
        nowhere are no refusal."""
        ...


class HubTokens:
    """Seals, opens and replaces a runner's stored token."""

    def __init__(self, repository: IWriteHubTokenRepository, keys: IHostTokenKeys, clock: IClock) -> None:
        self._repository = repository
        self._keys = keys
        self._clock = clock

    def ready_to_seal(self) -> HubTokens:
        """Itself, with the sealing key resolved now, so a refused key refuses here rather than at the first seal."""
        self._keys.sealing()
        return self

    def proven_to_seal(self) -> HubTokens:
        """Itself, after a trial seal, discarded: a directory key's current generation is read only as it seals."""
        self.seal_first("", "trial")
        return self

    def stored(self, runner_id: str) -> StoredToken:
        """The runner's stored-token outcome; never raises for a row that does not open."""
        row = self._repository.sealed(runner_id)
        return StoredToken.absent() if row is None else open_token(self._keys.opening(), row)

    def revision(self, runner_id: str) -> int | None:
        """The revision the runner's row is at, or ``None`` when it holds none — one primary-key read."""
        row = self._repository.sealed(runner_id)
        return None if row is None else row.revision

    def seal_first(self, runner_id: str, token: str) -> SealedValue:
        """``token`` sealed as the runner's first row, for a writer that inserts it on its own transaction."""
        value = SecretValue.entered(token)
        return seal_token(self._keys.sealing(), runner_id, value)

    def seal_if_absent(self, runner_id: str, token: SecretValue) -> bool:
        """Seal ``token`` as the runner's first row, unless it holds one; whether it was sealed."""
        sealed = seal_token(self._keys.sealing(), runner_id, token)
        return self._repository.seal_if_absent(runner_id, sealed, at=self._clock.now())

    def replace(self, runner_id: str, raw: str, *, verdict: ITokenVerdict | None) -> int:
        """Seal ``raw`` at the runner's next revision; the revision written. :class:`SecretValueBlank` for a blank
        value, :class:`HubTokenRetired` when the runner's held ``verdict`` refuses it (:func:`refuse_retired`)."""
        token = SecretValue.entered(raw)
        refuse_retired(runner_id, verdict)
        # Resolved outside the repository's transaction: a first key is minted on the filesystem.
        cipher = self._keys.sealing()

        def seal(revision: int) -> SealedValue:
            return seal_token(cipher, runner_id, token, revision=revision)

        return self._repository.replace(runner_id, seal, at=self._clock.now())


class RunnerHubTokenSource:
    """One runner's row as the held token reads it at each identity check."""

    def __init__(self, tokens: HubTokens, runner_id: str) -> None:
        self._tokens = tokens
        self._runner_id = runner_id

    def revision(self) -> int | None:
        return self._tokens.revision(self._runner_id)

    def stored(self) -> StoredToken:
        return self._tokens.stored(self._runner_id)
