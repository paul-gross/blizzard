"""An urgency's refusals of a mark: the shared mark rules, answered in the urgency's own error vocabulary."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from winter_fleet.foundation.marks import MarkConflict, MarkRefused
from winter_fleet.hub.domain.config.errors import ConfigFieldError


class UrgencyMarkConflict(ConfigFieldError):
    """A write would leave an urgency carrying both an emoji and an icon."""

    code = "urgency_mark_conflict"

    def __init__(self) -> None:
        super().__init__(
            "icon", "an urgency carries an emoji or an icon, not both; clear one with null to set the other"
        )


@contextmanager
def mark_refusals() -> Generator[None, None, None]:
    """Raise a mark refused inside the block as the urgency field error it is."""
    try:
        yield
    except MarkConflict as exc:
        raise UrgencyMarkConflict() from exc
    except MarkRefused as exc:
        raise ConfigFieldError(exc.field, exc.message) from exc
