"""The host's liveness cutoffs at their omitted-setting defaults, for cases whose subject is not the cutoff's value."""

from __future__ import annotations

from datetime import timedelta

from winter_fleet.runner.leases.activity import DEFAULT_HUNG_AFTER_SECONDS, DEFAULT_NO_PROGRESS_AFTER_SECONDS

HUNG_AFTER = timedelta(seconds=DEFAULT_HUNG_AFTER_SECONDS)
NO_PROGRESS_AFTER = timedelta(seconds=DEFAULT_NO_PROGRESS_AFTER_SECONDS)
