"""``HubNoticedRetirement`` is built only over the notices the host tick drains."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest

from blizzard.foundation.clock import FixedClock
from blizzard.runner.hosting.ports import IWriteHostedRunnerRepository
from blizzard.runner.hosting.retirement import HubNoticedRetirement


def test_a_retirement_is_not_built_without_the_notices_it_reports_to() -> None:
    with pytest.raises(TypeError, match="notices"):
        HubNoticedRetirement(  # pyright: ignore[reportCallIssue]
            "rn_one", cast(IWriteHostedRunnerRepository, object()), FixedClock(datetime(2026, 12, 7, tzinfo=UTC))
        )
