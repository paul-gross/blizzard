"""Why a delivery turn sent its chunk back — a bounce's cause."""

from __future__ import annotations

from enum import StrEnum


class BounceCause(StrEnum):
    """Why a bounce sent its chunk back: a landing answer that sends work back, or a poll that ran out its time."""

    #: The branch no longer merges cleanly onto its base.
    CONFLICT = "conflict"
    #: The change's own checks or landing failed.
    FAILURE = "failure"
    #: The change's base was already failing its checks.
    INHERITED_FAILURE = "inherited-failure"
    #: A hub node's poll exceeded its ``poll_timeout``.
    POLL_TIMEOUT = "poll-timeout"
