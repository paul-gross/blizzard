"""A host's report — the record it refreshes on every tick, and the change it publishes."""

from __future__ import annotations

from dataclasses import dataclass, replace

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.runners.host import Host, HostNameTaken, HostReport, IWriteHostRegistry
from winter_fleet.hub.domain.runners.marks import MarkStatement, ReportedMarks
from winter_fleet.hub.domain.runners.registration import LiveOfflineCutoff

_log = get_logger("winter_fleet.hub.host_report")


@domain_model
@dataclass(frozen=True)
class Reported:
    """What one report recorded: whether it was the host's first since it was added, the name the host now holds, and
    whether it ``changed`` what the hub held — or found the host offline. A bare liveness refresh is not a change."""

    first: bool
    name: str
    changed: bool
    #: The digest of the reported mark's icon when the tenant does not hold it.
    mark_icon_wanted: str | None = None


class HostReportService:
    """Record a host's report, which doubles as its heartbeat and so is never refused over its content."""

    def __init__(
        self, *, hosts: IWriteHostRegistry, marks: ReportedMarks, clock: IClock, cutoff: LiveOfflineCutoff
    ) -> None:
        self._hosts = hosts
        self._marks = marks
        self._clock = clock
        self._cutoff = cutoff

    def report(self, held: Host, reported: HostReport, *, mark: MarkStatement | None = None) -> Reported:
        """Record ``reported`` against ``held``, the host its bearer token names, with what ``mark`` states.
        A retired host raises :class:`~winter_fleet.hub.domain.runners.host.HostRetired` before any write."""
        now = self._clock.now()
        threshold = self._cutoff.threshold()
        judged = self._marks.judge(mark, held=held.mark, owner_id=held.host_id)
        reported = replace(reported, mark=judged.mark)
        decision = held.report(
            reported,
            other_live_names=self._hosts.live_names(excluding=held.host_id),
            now=now,
            threshold=threshold,
        )
        name = decision.name
        try:
            first = self._hosts.record_report(held.host_id, reported, name=name, at=now)
        except HostNameTaken:
            # A rename that lost a race for the name is not recorded; the report still lands as the heartbeat.
            name = None
            first = self._hosts.record_report(held.host_id, reported, name=None, at=now)
        name = name or held.name
        _log.info("host reported", host_id=held.host_id, name=name, first_time=first, changed=decision.changed or first)
        return Reported(first=first, name=name, changed=decision.changed or first, mark_icon_wanted=judged.icon_wanted)
