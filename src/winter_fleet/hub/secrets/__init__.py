"""The hub's bindings of the secret sealing — its key source, variable names, refusals, and reader.

The key is a process setting (``bzh:config-read-on-use`` Scope): ``WH_SECRET_KEY`` (or its deprecated
``BZ_HUB_SECRET_KEY``), when set, is the only source; otherwise ``data/auth/secret-keys/`` holds the generations."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from winter_fleet.foundation.secrets.factories import key_exists, key_provider
from winter_fleet.foundation.secrets.key_variables import KeyVariables
from winter_fleet.foundation.secrets.sealing import IRotatableKeyProvider, ISealedSecretRepository, ISecretCipher
from winter_fleet.foundation.setting_names import HUB_SECRET_KEY, HUB_SECRET_KEY_PREVIOUS, SettingConflict
from winter_fleet.hub.config import ConfigError
from winter_fleet.hub.domain.config.secrets import (
    ISecretCatalog,
    ISecretReader,
    RevealedSecret,
    SecretName,
    SecretNotFound,
    require_revealable,
)
from winter_fleet.hub.layout import SECRET_KEYS_PARTS

ENV_SECRET_KEY = HUB_SECRET_KEY.name
ENV_SECRET_KEY_PREVIOUS = HUB_SECRET_KEY_PREVIOUS.name
HUB_KEY_VARIABLES = KeyVariables(current=ENV_SECRET_KEY, previous=ENV_SECRET_KEY_PREVIOUS)


def _key_variables(environ: Mapping[str, str]) -> KeyVariables:
    """The key variables under the names that supply them, so a refusal names the variable actually set; a pair
    whose two names disagree is a :class:`ConfigError`."""
    try:
        HUB_SECRET_KEY.read(environ)
        HUB_SECRET_KEY_PREVIOUS.read(environ)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc
    return KeyVariables(
        current=HUB_SECRET_KEY.source(environ) or ENV_SECRET_KEY,
        previous=HUB_SECRET_KEY_PREVIOUS.source(environ) or ENV_SECRET_KEY_PREVIOUS,
    )


def secret_keys_dir(data_dir: Path) -> Path:
    return data_dir.joinpath(*SECRET_KEYS_PARTS)


def hub_key_provider(environ: Mapping[str, str], *, data_dir: Path) -> IRotatableKeyProvider:
    """The env source when the hub key variable is set, else the directory source —
    which mints its first generation when none exists."""
    return key_provider(
        environ, keys_dir=secret_keys_dir(data_dir), variables=_key_variables(environ), config_error=ConfigError
    )


def require_hub_key(environ: Mapping[str, str], *, data_dir: Path) -> None:
    """Refuse unless a hub key already exists — ``WH_SECRET_KEY`` set or a generation on disk —
    without minting one, as :func:`hub_key_provider` would."""
    if key_exists(environ, keys_dir=secret_keys_dir(data_dir), variables=_key_variables(environ)):
        return
    raise ConfigError(
        f"no hub key exists to seal secrets under — run `winter-fleet hub init` on this runtime or set {ENV_SECRET_KEY}"
    )


class StoreSecretReader:
    """Reveals a stored secret per use; refuses an unknown or retired name."""

    def __init__(self, *, catalog: ISecretCatalog, sealed: ISealedSecretRepository, cipher: ISecretCipher) -> None:
        self._catalog = catalog
        self._sealed = sealed
        self._cipher = cipher

    def reveal(self, name: SecretName) -> RevealedSecret:
        secret = self._sealed.get_sealed(name.value)
        if secret is None:
            raise SecretNotFound(name.value)
        require_revealable(name.value, retired=self._catalog.is_retired(name.value))
        return RevealedSecret(self._cipher.open(secret), secret.revision)


_store_secret_reader_conforms: type[ISecretReader] = StoreSecretReader


__all__ = [
    "ENV_SECRET_KEY",
    "ENV_SECRET_KEY_PREVIOUS",
    "HUB_KEY_VARIABLES",
    "StoreSecretReader",
    "hub_key_provider",
    "require_hub_key",
    "secret_keys_dir",
]
