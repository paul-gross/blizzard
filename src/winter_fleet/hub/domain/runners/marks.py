"""A host's and a runner's own mark: what a report's statement of it does, and the icon upload a report asked for.

A report doubles as a heartbeat, so nothing it states of a mark is refused: a statement that breaks a mark's rules keeps
the mark held. An icon the tenant does not hold also keeps it, and the reply names the digest so the reporter uploads
the icon."""

from __future__ import annotations

import re
from dataclasses import dataclass

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.marks import Icon, Mark, MarkConflict, MarkRefused, parse_emoji
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.kernel.mark_icons import IReadMarkIcons, IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.kernel.unset import UNSET, UnsetType
from winter_fleet.hub.domain.runners.host import Host, HostLifecycleConflict, HostRetired, IWriteHostRegistry
from winter_fleet.hub.domain.runners.lifecycle_version import HostLifecycleVersion, RunnerLifecycleVersion
from winter_fleet.hub.domain.runners.registration import (
    IWriteRunnerRegistry,
    RunnerLifecycleConflict,
    RunnerRegistration,
    RunnerRetired,
)

_log = get_logger("winter_fleet.hub.marks")

_DIGEST = re.compile(r"[0-9a-f]{64}")

_UPLOAD = "mark icon upload"


@domain_model
@dataclass(frozen=True)
class MarkStatement:
    """What a report states of its reporter's mark, unjudged. Neither member set states there is none; ``readable`` is
    false for a statement of no known shape."""

    emoji: str | None = None
    icon_digest: str | None = None
    readable: bool = True

    def mark(self) -> Mark | None:
        """The mark stated, ``None`` for none; :class:`MarkRefused` for one that breaks a mark's rules."""
        if not self.readable:
            raise MarkRefused("mark", "must state an emoji or an icon digest, or null for both")
        if self.emoji is not None and self.icon_digest is not None:
            raise MarkConflict()
        if self.icon_digest is not None and _DIGEST.fullmatch(self.icon_digest) is None:
            raise MarkRefused("icon_digest", "must be a hex SHA-256 digest")
        return Mark.of(None if self.emoji is None else parse_emoji(self.emoji), self.icon_digest)


@domain_model
@dataclass(frozen=True)
class JudgedMark:
    """What a report's statement does: the ``mark`` to record — ``None`` clears it, :data:`UNSET` keeps the held one —
    and the digest of an icon the tenant does not hold, which the reply asks for."""

    mark: Mark | None | UnsetType = UNSET
    icon_wanted: str | None = None


class ReportedMarks:
    """Judges a report's mark against the one held and the icons the tenant holds."""

    def __init__(self, *, icons: IReadMarkIcons) -> None:
        self._icons = icons

    def judge(self, statement: MarkStatement | None, *, held: Mark | None, owner_id: str) -> JudgedMark:
        """What ``statement``, reported by ``owner_id``, does to its ``held`` mark; ``None`` states nothing and keeps
        it. Never raises over what is stated."""
        if statement is None:
            return JudgedMark()
        try:
            mark = statement.mark()
        except MarkRefused as refused:
            _log.warning("reported mark passed over", owner_id=owner_id, field=refused.field, detail=refused.message)
            return JudgedMark()
        if mark is None or mark == held or mark.icon_digest is None or self._icons.holds(mark.icon_digest):
            return JudgedMark(mark)
        return JudgedMark(icon_wanted=mark.icon_digest)


class MarkIconUploads:
    """Takes the icon a report was asked for, and makes it the uploader's mark in the unit that holds it. Each upload
    answers whether it changed the mark the hub held. The write lands only on the lifecycle read: an unretired
    uploader's next transition is its retirement, so one that moved is refused as retired and nothing is held."""

    def __init__(
        self,
        *,
        icons: IWriteMarkIcons,
        runners: IWriteRunnerRegistry,
        hosts: IWriteHostRegistry,
        transactions: IHubTransactions,
    ) -> None:
        self._icons = icons
        self._runners = runners
        self._hosts = hosts
        self._transactions = transactions

    def for_runner(self, runner: RunnerRegistration, icon: Icon) -> bool:
        """A retired runner, or one retired before the write lands, raises :class:`RunnerRetired`."""
        runner.refuse_if_retired(action=_UPLOAD)
        mark = Mark(icon_digest=icon.digest)
        version = RunnerLifecycleVersion(runner.runner_id, runner.lifecycle_version)
        try:
            with self._transactions.begin() as transaction:
                self._icons.hold(icon, transaction=transaction)
                self._runners.record_mark(version, mark, transaction=transaction)
        except RunnerLifecycleConflict as exc:
            raise RunnerRetired(runner.runner_id, action=_UPLOAD) from exc
        return mark != runner.mark

    def for_host(self, host: Host, icon: Icon) -> bool:
        """A retired host, or one retired before the write lands, raises :class:`HostRetired`."""
        host.refuse_if_retired(action=_UPLOAD)
        mark = Mark(icon_digest=icon.digest)
        version = HostLifecycleVersion(host.host_id, host.lifecycle_version)
        try:
            with self._transactions.begin() as transaction:
                self._icons.hold(icon, transaction=transaction)
                self._hosts.record_mark(version, mark, transaction=transaction)
        except HostLifecycleConflict as exc:
            raise HostRetired(host.host_id, action=_UPLOAD) from exc
        return mark != host.mark
