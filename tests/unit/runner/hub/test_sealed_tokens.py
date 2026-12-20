"""A runner's sealed hub token binds its runner id and revision (unit tier)."""

from __future__ import annotations

import base64
import dataclasses
import os
import stat
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.secrets.sealing import ISecretCipher, SealedValue
from winter_fleet.foundation.secrets.value import SecretValue, SecretValueBlank
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_keys import (
    ENV_HOST_SECRET_KEY,
    host_key_provider,
    host_token_keys,
    sealing_key_provider,
)
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hub.sealed_tokens import (
    HubTokenRetired,
    HubTokens,
    SealedHubToken,
    StoredToken,
    StoredTokenState,
)
from winter_fleet.runner.transactions import RunnerTransaction

_AT = datetime(2026, 11, 18, tzinfo=UTC)
_KEY = base64.b64encode(bytes(range(32))).decode()


class _Rows:
    """An in-memory hub-token repository."""

    def __init__(self) -> None:
        self.rows: dict[str, SealedHubToken] = {}

    def sealed(self, runner_id: str) -> SealedHubToken | None:
        return self.rows.get(runner_id)

    def key_ids(self) -> frozenset[str]:
        return frozenset(row.sealed.key_id for row in self.rows.values())

    def held_runner_ids(self) -> frozenset[str]:
        return frozenset(self.rows)

    def seal_if_absent(
        self, runner_id: str, sealed: SealedValue, *, at: datetime, transaction: RunnerTransaction | None = None
    ) -> bool:
        if runner_id in self.rows:
            return False
        self.rows[runner_id] = SealedHubToken(runner_id, 1, sealed, at)
        return True

    def replace(self, runner_id: str, seal: Callable[[int], SealedValue], *, at: datetime) -> int:
        held = self.rows.get(runner_id)
        revision = 1 if held is None else held.revision + 1
        self.rows[runner_id] = SealedHubToken(runner_id, revision, seal(revision), at)
        return revision

    def drop(self, runner_id: str) -> bool:
        return self.rows.pop(runner_id, None) is not None


def _tokens(tmp_path: Path) -> tuple[HubTokens, _Rows]:
    rows = _Rows()
    keys = host_token_keys({ENV_HOST_SECRET_KEY: _KEY}, HostLayout(tmp_path), rows)
    return HubTokens(rows, keys, FixedClock(_AT)), rows


def test_a_sealed_token_opens_only_under_its_runner_and_revision(tmp_path: Path) -> None:
    tokens, rows = _tokens(tmp_path)
    assert tokens.seal_if_absent("rn_a", SecretValue("tok-a"))
    assert tokens.stored("rn_a") == StoredToken.opened("tok-a", 1)

    rows.rows["rn_b"] = dataclasses.replace(rows.rows["rn_a"], runner_id="rn_b")
    assert tokens.stored("rn_b").state is StoredTokenState.UNREADABLE

    rows.rows["rn_a"] = dataclasses.replace(rows.rows["rn_a"], revision=2)
    assert tokens.stored("rn_a").state is StoredTokenState.UNREADABLE


def test_a_row_with_no_cipher_to_open_it_is_unreadable(tmp_path: Path) -> None:
    tokens, rows = _tokens(tmp_path)
    assert tokens.seal_if_absent("rn_a", SecretValue("tok-a"))
    keyless = HubTokens(rows, host_token_keys({}, HostLayout(tmp_path), rows), FixedClock(_AT))

    assert keyless.stored("rn_a") == StoredToken.unreadable(rows.rows["rn_a"].sealed.key_id, 1)
    assert keyless.stored("rn_b") == StoredToken.absent()


def test_seal_if_absent_never_overwrites(tmp_path: Path) -> None:
    tokens, _ = _tokens(tmp_path)
    assert tokens.seal_if_absent("rn_a", SecretValue("first"))
    assert not tokens.seal_if_absent("rn_a", SecretValue("second"))
    assert tokens.stored("rn_a") == StoredToken.opened("first", 1)


class _Verdict:
    def __init__(self, *, retired: bool) -> None:
        self._retired = retired

    def token_retired(self) -> bool:
        return self._retired


def test_replace_seals_at_the_next_revision_and_refuses_blank_and_retired(tmp_path: Path) -> None:
    tokens, rows = _tokens(tmp_path)
    assert tokens.stored("rn_a") == StoredToken.absent()
    assert tokens.replace("rn_a", "one", verdict=None) == 1
    assert tokens.replace("rn_a", "two", verdict=_Verdict(retired=False)) == 2
    assert tokens.stored("rn_a") == StoredToken.opened("two", 2)
    with pytest.raises(SecretValueBlank):
        tokens.replace("rn_a", "  ", verdict=None)
    with pytest.raises(HubTokenRetired):
        tokens.replace("rn_a", "three", verdict=_Verdict(retired=True))
    assert rows.rows["rn_a"].revision == 2


def test_the_host_key_variable_wins_over_the_directory(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    on_disk = host_key_provider({}, layout, mint=True)
    assert on_disk is not None
    keys = host_key_provider({ENV_HOST_SECRET_KEY: _KEY}, layout, mint=True)
    assert keys is not None
    assert keys.current().material == base64.b64decode(_KEY)
    assert keys.current().key_id != on_disk.current().key_id


def test_a_read_only_lookup_never_mints_and_a_sealing_one_mints_owner_only(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    assert host_key_provider({}, layout, mint=False) is None
    assert not layout.secret_keys_dir.exists()
    minted = host_key_provider({}, layout, mint=True)
    assert minted is not None
    current = minted.current()
    assert stat.S_IMODE(layout.secret_keys_dir.stat().st_mode) == 0o700
    for path in layout.secret_keys_dir.iterdir():
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    found = host_key_provider({}, layout, mint=False)
    assert found is not None and found.current().key_id == current.key_id


def test_a_malformed_host_key_variable_refuses(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        host_key_provider({ENV_HOST_SECRET_KEY: "not-a-key"}, HostLayout(tmp_path), mint=True)


def test_sealing_refuses_a_key_variable_when_the_hosts_rows_are_under_its_key_directory(tmp_path: Path) -> None:
    """Only the directory holds what the rows are sealed under, so the variable is not the key the host's service
    resolves; sealing under it would leave the row unreadable at the next start."""
    layout = HostLayout(tmp_path)
    on_disk = sealing_key_provider({}, layout, sealed_under=frozenset()).current().key_id
    with pytest.raises(ConfigError, match=ENV_HOST_SECRET_KEY):
        sealing_key_provider({ENV_HOST_SECRET_KEY: _KEY}, layout, sealed_under=frozenset({on_disk}))


def test_sealing_takes_the_key_variable_when_the_rows_are_under_it_or_under_no_key_here(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    sealing_key_provider({}, layout, sealed_under=frozenset())
    environ = {ENV_HOST_SECRET_KEY: _KEY}
    variable = host_key_provider(environ, layout, mint=False)
    assert variable is not None
    under_it = frozenset({variable.current().key_id})
    assert sealing_key_provider(environ, layout, sealed_under=under_it).current() == variable.current()
    lost = sealing_key_provider(environ, layout, sealed_under=frozenset({"gen-lost"}))
    assert lost.current() == variable.current()


def test_reading_a_keyless_host_opens_nothing_and_mints_nothing(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    rows = _Rows()
    keys = host_token_keys({}, layout, rows)
    assert keys.opening() is None
    assert HubTokens(rows, keys, FixedClock(_AT)).stored("rn_a") == StoredToken.absent()
    assert not layout.secret_keys_dir.exists()


def test_the_first_seal_mints_owner_only_and_a_later_read_opens_under_it(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    rows = _Rows()
    tokens = HubTokens(rows, host_token_keys({}, layout, rows), FixedClock(_AT))
    assert tokens.replace("rn_a", "tok-a", verdict=None) == 1
    assert stat.S_IMODE(layout.secret_keys_dir.stat().st_mode) == 0o700
    for path in layout.secret_keys_dir.iterdir():
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert tokens.stored("rn_a") == StoredToken.opened("tok-a", 1)


def test_a_keyless_reader_opens_under_a_key_minted_after_it_was_built(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    rows = _Rows()
    reader = HubTokens(rows, host_token_keys({}, layout, rows), FixedClock(_AT))
    HubTokens(rows, host_token_keys({}, layout, rows), FixedClock(_AT)).replace("rn_a", "tok-a", verdict=None)
    assert reader.stored("rn_a") == StoredToken.opened("tok-a", 1)


def test_only_proving_to_seal_reads_the_current_generation_and_it_writes_no_row(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    rows = _Rows()
    tokens = HubTokens(rows, host_token_keys({}, layout, rows), FixedClock(_AT))
    assert tokens.proven_to_seal() is tokens
    assert rows.rows == {}
    for key in layout.secret_keys_dir.glob("*.key"):
        key.unlink()

    assert tokens.ready_to_seal() is tokens
    with pytest.raises(ConfigError, match="is missing from"):
        tokens.proven_to_seal()


def test_a_stranded_key_variable_refuses_at_the_seal_even_after_a_read(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    rows = _Rows()
    HubTokens(rows, host_token_keys({}, layout, rows), FixedClock(_AT)).replace("rn_a", "tok-a", verdict=None)
    held = rows.rows["rn_a"]

    tokens = HubTokens(rows, host_token_keys({ENV_HOST_SECRET_KEY: _KEY}, layout, rows), FixedClock(_AT))
    assert tokens.stored("rn_a").state is StoredTokenState.UNREADABLE
    # A refusal caches nothing, so each seal checks again.
    for _ in range(2):
        with pytest.raises(ConfigError, match=ENV_HOST_SECRET_KEY):
            tokens.replace("rn_a", "tok-b", verdict=None)
    with pytest.raises(ConfigError, match=ENV_HOST_SECRET_KEY):
        tokens.ready_to_seal()
    assert rows.rows["rn_a"] == held


def test_a_malformed_key_variable_refuses_when_the_keys_are_built(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        host_token_keys({ENV_HOST_SECRET_KEY: "not-a-key"}, HostLayout(tmp_path), _Rows())


def test_concurrent_first_seals_mint_one_generation(tmp_path: Path) -> None:
    layout = HostLayout(tmp_path)
    entered = threading.Barrier(2)

    class _SlowRows(_Rows):
        def key_ids(self) -> frozenset[str]:
            # Holds the first seal inside its resolution long enough for the second to arrive.
            threading.Event().wait(0.05)
            return super().key_ids()

    keys = host_token_keys({}, layout, _SlowRows())
    sealed: list[ISecretCipher] = []

    def seal() -> None:
        entered.wait()
        sealed.append(keys.sealing())

    threads = [threading.Thread(target=seal) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    first, second = sealed
    assert first is second


def test_replace_resolves_the_key_before_the_repository_transaction_and_only_once_unrefused(tmp_path: Path) -> None:
    calls: list[str] = []
    provider = host_key_provider({ENV_HOST_SECRET_KEY: _KEY}, HostLayout(tmp_path), mint=True)
    assert provider is not None

    class _Keys:
        def opening(self) -> ISecretCipher | None:
            return secret_cipher(provider)

        def sealing(self) -> ISecretCipher:
            calls.append("key")
            return secret_cipher(provider)

    class _Ordered(_Rows):
        def replace(self, runner_id: str, seal: Callable[[int], SealedValue], *, at: datetime) -> int:
            calls.append("transaction")
            return super().replace(runner_id, seal, at=at)

    tokens = HubTokens(_Ordered(), _Keys(), FixedClock(_AT))
    with pytest.raises(SecretValueBlank):
        tokens.replace("rn_a", "  ", verdict=None)
    with pytest.raises(HubTokenRetired):
        tokens.replace("rn_a", "tok", verdict=_Verdict(retired=True))
    assert calls == []
    tokens.replace("rn_a", "tok", verdict=None)
    assert calls == ["key", "transaction"]
