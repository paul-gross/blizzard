"""The hub refuses to start when a stored secret's key generation is missing (component tier).

Proven on ``build_hosted_app`` itself — ``tests/support/scaffolding.py::build_hub`` bypasses it —
the ``tests/component/hub/test_app_platform_tracing.py`` shape."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support.config_inputs import build_hosted_hub_app, hosted_engine, init_hub
from tests.support.scaffolding import OP, config_authoring, hub_store_connections
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.config import ConfigError, HubConfig
from winter_fleet.hub.domain.config.secrets import SecretName
from winter_fleet.hub.secrets import (
    ENV_SECRET_KEY,
    ENV_SECRET_KEY_PREVIOUS,
    hub_key_provider,
    secret_keys_dir,
)
from winter_fleet.hub.store.internal.secret_store import SecretStore

_NOW = datetime(2026, 10, 4, tzinfo=UTC)
_ENV_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="


@pytest.fixture(autouse=True)
def _no_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_SECRET_KEY, raising=False)
    monkeypatch.delenv(ENV_SECRET_KEY_PREVIOUS, raising=False)


def _seed_secret(config: HubConfig) -> str:
    """Seal one secret under the runtime's current generation; returns that key id."""
    keys = hub_key_provider({}, data_dir=config.data_dir)
    engine = create_engine_from_url(config.db_url)
    try:
        config_authoring(engine, keys=keys, clock=FixedClock(_NOW)).create_secret(SecretName.parse("gh"), "tok", OP)
    finally:
        engine.dispose()
    return keys.current().key_id


def _build(config: HubConfig) -> None:
    hosted_engine(build_hosted_hub_app(config)).dispose()


def test_init_mints_the_first_key_generation(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")

    meta = secret_keys_dir(config.data_dir) / "meta.json"
    assert meta.is_file()


def test_init_mints_nothing_under_the_env_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_SECRET_KEY, _ENV_KEY)

    config = init_hub(tmp_path / "hub")

    assert not secret_keys_dir(config.data_dir).exists()


def test_the_hub_starts_when_every_row_is_covered(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    _seed_secret(config)

    _build(config)


def test_the_hub_refuses_to_start_naming_a_missing_generation(tmp_path: Path) -> None:
    config = init_hub(tmp_path / "hub")
    key_id = _seed_secret(config)
    (secret_keys_dir(config.data_dir) / f"{key_id}.key").rename(tmp_path / "moved-away.key")

    with pytest.raises(ConfigError, match=key_id):
        _build(config)


def test_a_retired_row_still_needs_its_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = init_hub(tmp_path / "hub")
    key_id = _seed_secret(config)
    engine = create_engine_from_url(config.db_url)
    try:
        record = SecretStore(hub_store_connections(engine)).get("gh")
        assert record is not None
        config_authoring(
            engine, keys=hub_key_provider({}, data_dir=config.data_dir), clock=FixedClock(_NOW)
        ).retire_secret(record, OP)
    finally:
        engine.dispose()
    monkeypatch.setenv(ENV_SECRET_KEY, _ENV_KEY)

    with pytest.raises(ConfigError, match=key_id):
        _build(config)
