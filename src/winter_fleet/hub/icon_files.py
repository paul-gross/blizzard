"""An icon file as the hub takes it: its media type, told by its suffix, and its bytes in base64."""

from __future__ import annotations

import base64
from pathlib import Path

#: The media type each accepted suffix states; the hub holds the bytes to it.
_MEDIA_TYPES = {".png": "image/png", ".webp": "image/webp"}


def icon_document(path: Path) -> dict[str, str] | None:
    """The ``icon`` value for the file at ``path``; ``None``, reading nothing, for one not named .png or .webp. A file
    that cannot be read raises :class:`OSError`."""
    media_type = _MEDIA_TYPES.get(path.suffix.lower())
    if media_type is None:
        return None
    return {"media_type": media_type, "data": base64.b64encode(path.read_bytes()).decode("ascii")}
