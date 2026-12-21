"""The host's key — the generations its runners' hub tokens are sealed under.

The key is a process setting (``bzh:config-read-on-use`` Scope): ``WR_HOST_SECRET_KEY`` (or its deprecated
``BZ_HOST_SECRET_KEY``), when set, is the only source, with ``WR_HOST_SECRET_KEY_PREVIOUS`` readable beside it for a
rotation; otherwise the host directory's ``data/secret-keys/`` holds the generations. A verb that seals mints the
directory's first generation; a read-only verb never does. A verb sealing on a stopped host resolves the key as its
service would, so it refuses an environment the host's rows show is not the service's."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

from winter_fleet.foundation.secrets.factories import key_exists, key_provider, secret_cipher
from winter_fleet.foundation.secrets.key_variables import KeyVariables
from winter_fleet.foundation.secrets.sealing import IRotatableKeyProvider, ISecretCipher
from winter_fleet.foundation.setting_names import (
    RUNNER_HOST_SECRET_KEY,
    RUNNER_HOST_SECRET_KEY_PREVIOUS,
    SettingConflict,
    resolved,
)
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hub.sealed_tokens import IHostTokenKeys, IReadHubTokenRepository

ENV_HOST_SECRET_KEY = RUNNER_HOST_SECRET_KEY.name
ENV_HOST_SECRET_KEY_PREVIOUS = RUNNER_HOST_SECRET_KEY_PREVIOUS.name
HOST_KEY_VARIABLES = KeyVariables(current=ENV_HOST_SECRET_KEY, previous=ENV_HOST_SECRET_KEY_PREVIOUS)


def key_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` with the host key under its Winter names, whichever name supplied it."""
    try:
        return resolved((RUNNER_HOST_SECRET_KEY, RUNNER_HOST_SECRET_KEY_PREVIOUS), environ)
    except SettingConflict as exc:
        raise ConfigError(str(exc)) from exc


def _variables(environ: Mapping[str, str]) -> KeyVariables:
    """The key variables under the names that supply them, so a refusal names the variable actually set."""
    return KeyVariables(
        current=RUNNER_HOST_SECRET_KEY.source(environ) or ENV_HOST_SECRET_KEY,
        previous=RUNNER_HOST_SECRET_KEY_PREVIOUS.source(environ) or ENV_HOST_SECRET_KEY_PREVIOUS,
    )


def host_key_provider(environ: Mapping[str, str], layout: HostLayout, *, mint: bool) -> IRotatableKeyProvider | None:
    """The env source when ``WR_HOST_SECRET_KEY`` is set, else the directory source. With ``mint``, the directory's
    first generation is minted when none exists; without it, ``None`` answers a host that holds no key yet. A
    malformed variable raises :class:`ConfigError`."""
    key_environ(environ)
    if not mint and not key_exists(environ, keys_dir=layout.secret_keys_dir, variables=_variables(environ)):
        return None
    return _provider(environ, layout)


def sealing_key_provider(
    environ: Mapping[str, str], layout: HostLayout, *, sealed_under: frozenset[str]
) -> IRotatableKeyProvider:
    """The key a verb seals under, resolved as :func:`host_key_provider` with ``mint`` resolves it. Raises
    :class:`ConfigError` when ``WR_HOST_SECRET_KEY`` is set but a generation in ``sealed_under`` — those the host's
    rows are sealed under — is in its ``data/secret-keys/`` instead: the variable is then not the host's key."""
    keys = _provider(environ, layout)
    environ = key_environ(environ)
    stranded = sealed_under - keys.available_ids()
    if (
        stranded
        and environ.get(ENV_HOST_SECRET_KEY)
        and key_exists({}, keys_dir=layout.secret_keys_dir, variables=HOST_KEY_VARIABLES)
        and stranded & _provider({}, layout).available_ids()
    ):
        raise ConfigError(
            f"{ENV_HOST_SECRET_KEY} is set, but this host's hub tokens are sealed under the key in "
            f"{layout.secret_keys_dir}, so it is not the host's key; run this as the host's service runs, with "
            f"{ENV_HOST_SECRET_KEY} unset or set to the service's own"
        )
    return keys


class HostTokenKeys:
    """The host's key for its sealed tokens: the opening cipher is resolved at construction, and again while the host
    holds no key; the sealing cipher is resolved at the first seal, minting and refusing as
    :func:`sealing_key_provider` does. A malformed variable raises :class:`ConfigError` at construction."""

    def __init__(self, environ: Mapping[str, str], layout: HostLayout, sealed: IReadHubTokenRepository) -> None:
        self._environ = environ
        self._layout = layout
        self._sealed = sealed
        # Held across a mint, so concurrent first seals mint one generation.
        self._lock = threading.Lock()
        self._opening = self._resolve_opening()
        self._sealing: ISecretCipher | None = None

    def opening(self) -> ISecretCipher | None:
        with self._lock:
            if self._opening is None:
                self._opening = self._resolve_opening()
            return self._opening

    def sealing(self) -> ISecretCipher:
        with self._lock:
            # Never answered from the opening cipher, which was resolved without the stranding check.
            if self._sealing is None:
                keys = sealing_key_provider(self._environ, self._layout, sealed_under=self._sealed.key_ids())
                self._sealing = secret_cipher(keys)
            return self._sealing

    def _resolve_opening(self) -> ISecretCipher | None:
        keys = host_key_provider(self._environ, self._layout, mint=False)
        return None if keys is None else secret_cipher(keys)


_host_token_keys_conforms: type[IHostTokenKeys] = HostTokenKeys


class DeferredHostTokenKeys:
    """:class:`HostTokenKeys` built at the first use of a key, so a variable it refuses is refused there, by the caller
    that needs a key, and not as the container holding it opens."""

    def __init__(self, build: Callable[[], IHostTokenKeys]) -> None:
        self._build = build
        self._lock = threading.Lock()
        self._built: IHostTokenKeys | None = None

    def opening(self) -> ISecretCipher | None:
        return self._keys().opening()

    def sealing(self) -> ISecretCipher:
        return self._keys().sealing()

    def _keys(self) -> IHostTokenKeys:
        with self._lock:
            if self._built is None:
                self._built = self._build()
            return self._built


_deferred_host_token_keys_conforms: type[IHostTokenKeys] = DeferredHostTokenKeys


def host_token_keys(
    environ: Mapping[str, str], layout: HostLayout, sealed: IReadHubTokenRepository, *, deferred: bool = False
) -> IHostTokenKeys:
    """The host directory's key as its sealed tokens use it, over the rows ``sealed`` reads; ``deferred`` resolves
    nothing until a key is first used."""
    if deferred:
        return DeferredHostTokenKeys(lambda: HostTokenKeys(environ, layout, sealed))
    return HostTokenKeys(environ, layout, sealed)


def key_source(environ: Mapping[str, str], layout: HostLayout) -> str:
    """Where the host's key resolves from, in words."""
    environ = key_environ(environ)
    return f"${ENV_HOST_SECRET_KEY}" if environ.get(ENV_HOST_SECRET_KEY) else str(layout.secret_keys_dir)


def _provider(environ: Mapping[str, str], layout: HostLayout) -> IRotatableKeyProvider:
    key_environ(environ)
    return key_provider(
        environ, keys_dir=layout.secret_keys_dir, variables=_variables(environ), config_error=ConfigError
    )
