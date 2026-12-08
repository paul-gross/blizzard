"""The urgency retire-refusal vocabulary."""

from __future__ import annotations

from enum import StrEnum


class UrgencyRetireRefusal(StrEnum):
    """Why a retire by the reading caller, naming no destination, is refused. A view answers ``None`` when no retire
    rule refuses it; the permission a retire needs on its own is not part of the answer."""

    #: The urgency is the tenant's default.
    IS_DEFAULT = "is_default"
    #: Open chunks carry the urgency and the caller may not move them; naming a destination cannot cure it.
    MOVE_REFUSED = "move_refused"
    #: Open chunks carry the urgency and the caller may move them; a retire naming a destination clears it.
    IN_USE = "in_use"
