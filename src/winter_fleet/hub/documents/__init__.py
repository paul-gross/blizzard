"""The documents the hub ingests, decoded to plain mappings through the config codec seam.

This module is the seam's selection point: it binds the YAML and JSON codecs and answers which one serves a media
type or a path (``bzh:pluggable-seams``). The seam itself — :class:`IConfigCodec` — is
``src/winter_fleet/hub/documents/codec.py``."""

from __future__ import annotations

from pathlib import PurePath

from winter_fleet.hub.documents.codec import ConfigDecodeError, ConfigEncodeError, IConfigCodec
from winter_fleet.hub.documents.internal.json_codec import JSON_CODEC
from winter_fleet.hub.documents.internal.toml_codec import TOML_CODEC, decode_toml_value
from winter_fleet.hub.documents.internal.yaml_codec import YAML_CODEC, LiteralBlock

__all__ = [
    "CONFIG_CODECS",
    "JSON_CODEC",
    "TOML_CODEC",
    "YAML_CODEC",
    "ConfigDecodeError",
    "ConfigEncodeError",
    "IConfigCodec",
    "LiteralBlock",
    "accepted_extensions",
    "codec_for_media_type",
    "codec_for_path",
    "decode_toml_value",
]

#: Every binding, YAML first.
CONFIG_CODECS: tuple[IConfigCodec, ...] = (YAML_CODEC, JSON_CODEC, TOML_CODEC)


def codec_for_media_type(media_type: str) -> IConfigCodec | None:
    """The binding declaring ``media_type`` (parameters such as ``; charset=`` ignored), or ``None``."""
    bare = media_type.split(";", 1)[0].strip().lower()
    return next((codec for codec in CONFIG_CODECS if bare in codec.media_types), None)


def codec_for_path(path: str | PurePath) -> IConfigCodec | None:
    """The binding declaring ``path``'s extension (case-insensitive), or ``None``."""
    suffix = PurePath(path).suffix.lower()
    return next((codec for codec in CONFIG_CODECS if suffix in codec.extensions), None)


def accepted_extensions() -> tuple[str, ...]:
    """Every extension some binding declares, in registry order."""
    return tuple(extension for codec in CONFIG_CODECS for extension in codec.extensions)
