"""How an icon is served: so a browser draws it and never runs it, and holds it under its digest."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Request, Response, status

from winter_fleet.foundation.marks import Icon

_ICON_POLICY = "default-src 'none'"


def icon_responses(description: str) -> dict[int | str, dict[str, Any]]:
    """An icon route's declared answers, its ``200`` described by ``description``."""
    return {
        200: {"content": {"image/png": {}, "image/webp": {}}, "description": description},
        304: {"description": "The icon the client holds is current"},
    }


def icon_response(digest: str, request: Request, read: Callable[[], Icon | None]) -> Response | None:
    """The answer for the icon under ``digest``: ``304`` when ``If-None-Match`` names it, without calling ``read``;
    otherwise the bytes ``read`` answers, or ``None`` when it finds none."""
    etag = f'"{digest}"'
    headers = {"ETag": etag, "Content-Security-Policy": _ICON_POLICY, "X-Content-Type-Options": "nosniff"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    icon = read()
    return None if icon is None else Response(content=icon.data, media_type=icon.media_type.value, headers=headers)
