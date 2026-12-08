"""How a flow turn ended, or why a submission left its flows — a flow record entry's outcome."""

from __future__ import annotations

from enum import StrEnum


class FlowOutcome(StrEnum):
    """A ``turn-ended`` entry's outcome, or a ``withdrawn`` entry's reason for leaving."""

    #: The pass landed its submission.
    LANDED = "landed"
    #: The branch no longer merges cleanly onto its base.
    CONFLICT = "conflict"
    #: The pass failed the submission.
    FAILURE = "failure"
    #: The submission's base was already failing its checks.
    INHERITED_FAILURE = "inherited-failure"
    #: The pass waited on checks.
    PENDING = "pending"
    #: The pass waited on a merge outside the hub.
    AWAITING_MERGE = "awaiting-merge"
    #: The turn ended without its pass's answer.
    INTERRUPTED = "interrupted"
    #: The turn's driver ended it at the pass's deadline or the build's bound, routing nothing.
    CUT_OFF = "cut-off"
    #: The turn handed its chunk to a person.
    ESCALATED = "escalated"
    #: The visit's resources moved under the turn, or the submission left by any other move off its visit.
    SUPERSEDED = "superseded"
    #: The submission left because its chunk was stopped.
    STOPPED = "stopped"
    #: The submission left because its chunk was restarted past the visit.
    RESTARTED = "restarted"
    #: The submission left because its chunk was completed by an operator.
    COMPLETED = "completed"
