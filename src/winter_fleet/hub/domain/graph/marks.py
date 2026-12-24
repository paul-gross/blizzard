"""The mark a graph definition states: a graph's or a node's ``emoji:`` or inlined ``icon:``, read under the shared
mark rules. A refused mark is recorded, not raised, so validation names every one."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.marks import Icon, IconShape, Mark, MarkRefused, parse_emoji, parse_icon, require_one_mark
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.untyped import as_table

_ICON_KEYS = {"media_type", "data"}


@domain_model
@dataclass(frozen=True)
class AuthoredMark:
    """What a definition states: an emoji, or an icon with its bytes; ``refusal`` says why a stated mark is refused."""

    emoji: str | None = None
    icon: Icon | None = None
    refusal: str | None = None

    @classmethod
    def of(cls, emoji: object, icon: object) -> AuthoredMark:
        """The mark an ``emoji:`` and an ``icon:`` value state; null is an absent one."""
        try:
            parsed_emoji = None if emoji is None else parse_emoji(emoji)
            parsed_icon = None if icon is None else parse_icon(_shape(icon))
            require_one_mark(parsed_emoji, parsed_icon)
        except MarkRefused as exc:
            return cls(refusal=f"`{exc.field}` {exc.message}")
        return cls(parsed_emoji, parsed_icon)

    def stored(self) -> Mark | None:
        return Mark.of(self.emoji, None if self.icon is None else self.icon.digest)


NO_AUTHORED_MARK = AuthoredMark()


def _shape(raw: object) -> IconShape:
    """An inlined ``icon:`` value; a bare string is a file reference no client inlined."""
    if isinstance(raw, str):
        raise MarkRefused("icon", f"names the file `{raw}`, which was not inlined; mint the definition from its file")
    table = as_table(raw)
    if table is not None and set(table) == _ICON_KEYS:
        media_type, data = table["media_type"], table["data"]
        if isinstance(media_type, str) and isinstance(data, str):
            return IconShape(media_type, data)
    raise MarkRefused("icon", "must state a media_type and base64 data, and nothing else")
