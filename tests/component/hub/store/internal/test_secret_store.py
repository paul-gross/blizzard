"""``SecretStore``, the domain services, and the store-backed reader (component tier).

Migrated-to-head sqlite-on-disk, the ``tests/component/hub/store/internal/test_scope_store.py`` shape. Tampering
is done in raw SQL, the way a restored or hand-edited store would carry it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.scaffolding import OP, config_authoring, hub_store_connections, migrated_hub_at
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.secrets.factories import secret_cipher
from winter_fleet.foundation.secrets.sealing import SecretUnreadable
from winter_fleet.foundation.store import batching as batching_module
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.config.secrets import (
    SecretAlreadyExists,
    SecretName,
    SecretNotFound,
    SecretRetired,
    SecretRevisionConflict,
)
from winter_fleet.hub.secrets import StoreSecretReader, hub_key_provider
from winter_fleet.hub.store.internal.secret_store import SecretStore
from winter_fleet.hub.store.schema import secrets

_NOW = datetime(2026, 10, 4, 12, 0, 0, tzinfo=UTC)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine: Engine = create_engine_from_url(db_url)
        self.store = SecretStore(hub_store_connections(self.engine))
        self.clock = FixedClock(_NOW)
        keys = hub_key_provider({}, data_dir=tmp_path / "data")
        cipher = secret_cipher(keys)
        self.authoring = config_authoring(self.engine, keys=keys, clock=self.clock)
        self.reader = StoreSecretReader(catalog=self.store, sealed=self.store, cipher=cipher)

    def create(self, name: str, value: str) -> None:
        self.authoring.create_secret(SecretName.parse(name), value, OP)

    def raw(self, name: str):
        with self.engine.connect() as conn:
            return conn.execute(hub_store_connections(self.engine).select(secrets).where(secrets.c.name == name)).one()

    def overwrite(self, name: str, **values: object) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                hub_store_connections(self.engine).update(secrets).where(secrets.c.name == name).values(**values)
            )


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def test_create_stores_revision_one_and_no_plaintext(world: _World) -> None:
    world.create("gh", "tok-planted")

    record = world.store.get("gh")
    assert record is not None
    assert (record.revision, record.replaced_by, record.replaced_at, record.created_at) == (1, "op", _NOW, _NOW)
    assert "tok-planted" not in repr(tuple(world.raw("gh")))
    assert world.reader.reveal(SecretName.parse("gh")).value.expose() == "tok-planted"


def test_create_refuses_a_taken_name(world: _World) -> None:
    world.create("gh", "a")

    with pytest.raises(SecretAlreadyExists):
        world.create("gh", "b")


def test_replace_moves_to_the_next_revision_and_reseals(world: _World) -> None:
    world.create("gh", "old")
    first = world.raw("gh")
    world.clock.advance(timedelta(minutes=5))
    record = world.store.get("gh")
    assert record is not None

    replaced = world.authoring.replace_secret(record, "new", ChangeContext("alice", Door.API))

    assert (replaced.revision, replaced.replaced_by, replaced.created_at) == (2, "alice", _NOW)
    assert replaced.replaced_at == _NOW + timedelta(minutes=5)
    assert world.raw("gh").nonce != first.nonce
    revealed = world.reader.reveal(SecretName.parse("gh"))
    assert (revealed.value.expose(), revealed.revision) == ("new", 2)


def test_replace_from_a_stale_revision_is_a_conflict_naming_the_current_one(world: _World) -> None:
    world.create("gh", "v1")
    stale = world.store.get("gh")
    assert stale is not None
    world.authoring.replace_secret(stale, "v2", OP)

    with pytest.raises(SecretRevisionConflict) as caught:
        world.authoring.replace_secret(stale, "v3", OP)
    assert caught.value.current == 2
    assert world.reader.reveal(SecretName.parse("gh")).value.expose() == "v2"


def test_replace_with_a_mismatched_if_match_is_refused_before_writing(world: _World) -> None:
    world.create("gh", "v1")
    record = world.store.get("gh")
    assert record is not None

    with pytest.raises(SecretRevisionConflict) as caught:
        world.authoring.replace_secret(record, "v2", OP, if_match=7)
    assert caught.value.current == 1
    assert world.raw("gh").revision == 1


def test_a_retired_secret_refuses_replace_and_reveal_until_enabled(world: _World) -> None:
    world.create("gh", "v1")
    record = world.store.get("gh")
    assert record is not None

    world.authoring.retire_secret(record, OP)
    assert world.store.is_retired("gh")
    assert world.store.retired_names() == {"gh"}
    retired = world.store.get("gh")
    assert retired is not None
    with pytest.raises(SecretRetired):
        world.authoring.replace_secret(retired, "v2", OP)
    with pytest.raises(SecretRetired):
        world.reader.reveal(SecretName.parse("gh"))

    world.authoring.enable_secret(retired, OP)
    assert world.store.retired_names() == set()
    assert world.reader.reveal(SecretName.parse("gh")).value.expose() == "v1"


def test_every_metadata_load_carries_the_retired_state(world: _World) -> None:
    world.create("gh", "a")
    world.create("npm", "b")
    gh = world.store.get("gh")
    assert gh is not None
    assert gh.retired is False

    world.authoring.retire_secret(gh, OP)

    assert [r.retired for r in (world.store.get("gh"), world.store.get("npm")) if r is not None] == [True, False]
    many = world.store.get_many(["gh", "npm"])
    assert (many["gh"].retired, many["npm"].retired) == (True, False)
    assert {r.name: r.retired for r in world.store.list_all()} == {"gh": True, "npm": False}


def test_a_retire_then_enable_through_the_same_loaded_record_is_a_no_op_the_second_time(world: _World) -> None:
    world.create("gh", "v1")
    record = world.store.get("gh")
    assert record is not None

    assert world.authoring.retire_secret(record, OP) is True
    reloaded = world.store.get("gh")
    assert reloaded is not None
    assert world.authoring.retire_secret(reloaded, OP) is False
    assert world.authoring.enable_secret(reloaded, OP) is True


def test_reveal_refuses_an_unknown_name(world: _World) -> None:
    with pytest.raises(SecretNotFound):
        world.reader.reveal(SecretName.parse("absent"))


def test_a_ciphertext_copied_onto_another_row_fails_to_open(world: _World) -> None:
    world.create("gh", "tok-a")
    world.create("other", "tok-b")
    source = world.raw("gh")

    world.overwrite("other", ciphertext=source.ciphertext, nonce=source.nonce, key_id=source.key_id)

    with pytest.raises(SecretUnreadable):
        world.reader.reveal(SecretName.parse("other"))


def test_a_ciphertext_restored_at_an_older_revision_fails_to_open(world: _World) -> None:
    world.create("gh", "v1")
    old = world.raw("gh")
    record = world.store.get("gh")
    assert record is not None
    world.authoring.replace_secret(record, "v2", OP)

    world.overwrite("gh", ciphertext=old.ciphertext, nonce=old.nonce)

    with pytest.raises(SecretUnreadable):
        world.reader.reveal(SecretName.parse("gh"))


def test_catalog_reads_metadata_in_bulk_and_the_key_ids_in_use(world: _World) -> None:
    world.create("a", "x")
    world.create("b", "y")

    assert set(world.store.get_many(["a", "b", "absent"])) == {"a", "b"}
    assert world.store.get_many([]) == {}
    assert [r.name for r in world.store.list_all()] == ["a", "b"]
    assert world.store.key_ids_in_use() == {world.raw("a").key_id}


def test_get_many_reads_past_one_batch(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(batching_module, "BATCH_SIZE", 2)
    names = [f"s{i}" for i in range(5)]
    for name in names:
        world.create(name, "x")

    assert set(world.store.get_many([*names, "absent"])) == set(names)


def test_a_secret_name_is_a_slug() -> None:
    assert SecretName.parse("gh-token-2").value == "gh-token-2"
    with pytest.raises(ValueError, match="GH"):
        SecretName.parse("GH")
