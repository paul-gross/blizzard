"""The mark a runner or a host reports of itself, and the icon it uploads for one, as the domain takes them."""

from __future__ import annotations

from functools import partial

from winter_fleet.foundation.marks import Icon, IconShape, MarkRefused, parse_icon
from winter_fleet.hub.api import problems_admin
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.domain.runners.marks import MarkStatement
from winter_fleet.wire.mark import MarkIconUpload, MarkReport, UnreadableMark


def mark_statement(reported: MarkReport | UnreadableMark | None) -> MarkStatement | None:
    """What a report states of its mark; ``None`` when it states nothing."""
    match reported:
        case None:
            return None
        case UnreadableMark():
            return MarkStatement(readable=False)
        case MarkReport():
            return MarkStatement(emoji=reported.emoji, icon_digest=reported.icon_digest)


def uploaded_icon(upload: MarkIconUpload) -> Icon:
    """The icon ``upload`` carries; a 422 naming ``icon`` for one a mark may not be."""
    try:
        return parse_icon(IconShape(upload.media_type, upload.data))
    except MarkRefused as exc:
        raise ProblemHTTPException(
            partial(problems_admin.config_field_invalid_problem, "body", exc.field, exc.message, "value_error")
        ) from exc
