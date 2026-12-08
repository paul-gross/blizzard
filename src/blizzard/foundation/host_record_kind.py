"""The runner host's record-kind vocabulary — one definition."""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal


class RecordKind(StrEnum):
    """Which of the host's records a write names; the ``record_kind`` its change rows carry."""

    WORKSPACE = "workspace"
    SUBSCRIPTION = "subscription"


#: The ``record_kind`` the change rows of the host's own record carry.
HOST_RECORD_KIND: Final = "host"

#: The ``record_kind`` an apply's outcomes and refusals name for a runner's record; no host change row carries it.
RUNNER_RECORD_KIND: Final = "runner"

#: Every kind a host change row names: the host's own record, or one of its keyed records.
type HostChangeKind = Literal["host"] | RecordKind

#: Every kind an apply's outcome or refusal names. Its form is held by
#: ``test_the_committed_runner_document_keeps_the_apply_kind_open``.
type HostApplyKind = Literal["host", RecordKind.WORKSPACE, RecordKind.SUBSCRIPTION, "runner"]
