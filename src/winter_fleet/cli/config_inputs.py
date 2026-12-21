"""What a process's root reads once and hands to its config loader: the packaged flag registry, and whether config
reads are strict.

A process root calls these once; nothing beneath it reads them again."""

from __future__ import annotations

from importlib.resources import files
from typing import Final

from winter_fleet.foundation.flags import FlagRegistry, FlagRegistryError
from winter_fleet.foundation.setting_names import SettingName

_REGISTRY_PACKAGE: Final = "winter_fleet.foundation.flags"
_REGISTRY_FILE: Final = "registry.toml"


def packaged_flag_registry() -> FlagRegistry:
    """The flag registry packaged with the wheel; :class:`FlagRegistryError` when the file cannot be read."""
    source = files(_REGISTRY_PACKAGE).joinpath(_REGISTRY_FILE)
    try:
        text = source.read_text()
    except OSError as error:
        raise FlagRegistryError(f"{source}: cannot read the flag registry: {error}") from error
    return FlagRegistry.parse(text, str(source))


def strict_config(setting: SettingName) -> bool:
    """Whether this process reads its config strictly, raising on an undeclared key: its role's ``setting`` is
    ``1``."""
    return setting.read() == "1"
