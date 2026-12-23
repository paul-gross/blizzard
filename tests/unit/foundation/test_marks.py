"""The shared mark rules (unit tier): what an emoji and an icon may be, and that a mark is one of them."""

from __future__ import annotations

import base64

import pytest

from winter_fleet.foundation.marks import (
    ICON_MAX_BYTES,
    Icon,
    IconMediaType,
    IconShape,
    MarkConflict,
    MarkRefused,
    parse_emoji,
    parse_icon,
    require_one_mark,
)

_PNG = b"\x89PNG\r\n\x1a\n"
_WEBP = b"RIFF\x00\x00\x00\x00WEBP"


def _shape(media_type: str, data: bytes) -> IconShape:
    return IconShape(media_type, base64.b64encode(data).decode())


@pytest.mark.parametrize("emoji", ["🔥", "#️⃣", "1⃣", "👩‍👩‍👧‍👦"])
def test_an_emoji_is_taken_as_it_stands(emoji: str) -> None:
    assert parse_emoji(emoji) == emoji


@pytest.mark.parametrize("raw", ["", " ", "ok", "🔥 ", "🔥\x07", "\ud83d\ude80", "7", "🔥" * 17, 7, None])
def test_what_is_no_emoji_is_refused_on_emoji(raw: object) -> None:
    with pytest.raises(MarkRefused) as refused:
        parse_emoji(raw)
    assert refused.value.field == "emoji"


@pytest.mark.parametrize(
    ("media_type", "data"),
    [("image/png", _PNG + b"\x00" * (ICON_MAX_BYTES - len(_PNG))), ("image/webp", _WEBP)],
)
def test_a_png_or_webp_up_to_the_limit_is_an_icon(media_type: str, data: bytes) -> None:
    assert parse_icon(_shape(media_type, data)) == Icon(IconMediaType(media_type), data)


@pytest.mark.parametrize(
    ("shape", "reason"),
    [
        (_shape("image/svg+xml", b"<svg/>"), "SVG is refused"),
        (_shape("image/png", b"<svg/>"), "PNG or WebP image by its bytes"),
        (_shape("image/webp", _PNG), "its bytes are image/png"),
        (_shape("image/png", _PNG + b"\x00" * ICON_MAX_BYTES), "at most 32768 bytes"),
        (IconShape("image/png", "not base64!"), "must be base64"),
        ("mark.png", "must state a media_type"),
    ],
)
def test_what_is_no_icon_is_refused_on_icon(shape: object, reason: str) -> None:
    with pytest.raises(MarkRefused, match=reason) as refused:
        parse_icon(shape)
    assert refused.value.field == "icon"


def test_a_mark_is_an_emoji_or_an_icon_never_both() -> None:
    icon = Icon(IconMediaType.PNG, _PNG)
    require_one_mark("🔥", None)
    require_one_mark(None, icon)
    with pytest.raises(MarkConflict):
        require_one_mark("🔥", icon)
