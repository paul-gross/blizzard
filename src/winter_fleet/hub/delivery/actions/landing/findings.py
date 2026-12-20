"""The ``delivery-findings`` a visit ends with, and the one cause each unlanded repository's section names.

A findings record is one repository's dict: ``repo`` and ``decision``, ``number``/``url`` when it has a change to name,
``cause`` — a :class:`DeliveryCause` value — once it is unlanded, ``answer`` when the forge explained itself, and what
its decision names. :class:`Findings` renders them as the plain markdown a resolve worker reads; each unlanded section
carries one fixed-form `` Cause: `<slug>` `` line, the line a reader parses."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, ClassVar

from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.pr_markers import decode_pr_marker, latest_pr_marker


class DeliveryCause(StrEnum):
    """Why one repository did not land on the attempt that ended."""

    #: A conflicting change, update, or candidate merge.
    MERGE_CONFLICT = "merge-conflict"
    #: The repository lands by rebase and the forge cannot rebase the head.
    UNREBASEABLE = "unrebaseable"
    #: No allowed merge method is usable, or none is allowed.
    METHOD_REFUSED = "method-refused"
    NON_LINEAR = "non-linear"
    MULTI_COMMIT = "multi-commit"
    BRANCH_RULE_LINEAR_HISTORY = "branch-rule/linear-history"
    BRANCH_RULE_SIGNATURES = "branch-rule/signatures"
    BRANCH_RULE_REVIEW = "branch-rule/review"
    BRANCH_RULE_REQUIRED_CHECK = "branch-rule/required-check"
    BRANCH_RULE_OTHER = "branch-rule/other"
    #: Still behind its base when the attempt ended.
    BEHIND_BASE = "behind-base"
    #: A red check this change owns.
    CHECK_FAILED = "check-failed"
    #: A red check the base shares, including one whose re-run was refused.
    CHECK_INHERITED = "check-inherited"
    #: Reported checks unfinished, or none reported yet.
    CHECKS_PENDING = "checks-pending"
    #: No answer from the forge.
    FORGE_SILENT = "forge-silent"
    #: A credential or secret refused or unavailable.
    CREDENTIAL = "credential"
    #: The build or pass raised, overran, or could not record.
    LAND_ERROR = "land-error"
    #: An unadmitted head.
    FOREIGN_HEAD = "foreign-head"
    #: A draft, mergeability not computed, or a refusal the adapter cannot classify.
    MERGE_UNDECIDED = "merge-undecided"
    #: An unresolved, unlinked or ambiguous repository, unconverged commits, or an unknown action.
    VISIT_REFUSED = "visit-refused"
    #: Nothing wrong here; another repository decided the answer.
    HELD = "held"


# A findings record's decision: what its section shows.
WAIT = "wait"
FAILED = "failed"
FOREIGN = "foreign-head"
INHERITED_FAILURE = FlowOutcome.INHERITED_FAILURE.value
LANDED_RECORD = FlowOutcome.LANDED.value
CONFLICT_RECORD = FlowOutcome.CONFLICT.value
#: A merge the forge refused for good, at the head the change still carries.
REFUSED_RECORD = "refused"
#: A repository whose step asked for a person.
ESCALATED_RECORD = FlowOutcome.ESCALATED.value


def unread_record(repo: str, cause: DeliveryCause, detail: str = "") -> dict[str, Any]:
    """The record of an unlanded repository no check was read for."""
    record: dict[str, Any] = {"repo": repo, "decision": WAIT, "checks": None, "cause": str(cause)}
    return {**record, "detail": detail} if detail else record


def linked(records: Iterable[dict[str, Any]], markers: Sequence[StoredArtifact]) -> tuple[dict[str, Any], ...]:
    """``records``, each unlanded one that names no change given the newest ``delivery-pr/`` marker's — a change an
    earlier pass opened stays linked when the pass ending the visit could not read it."""

    def link(record: dict[str, Any]) -> dict[str, Any]:
        if "number" in record or "cause" not in record:
            return record
        row = latest_pr_marker(markers, record["repo"])
        marker = decode_pr_marker(row.name, row.epoch, row.data) if row else None
        return record if marker is None else {**record, "number": marker.number, "url": marker.url}

    return tuple(link(record) for record in records)


def visit_findings(
    unlanded: Iterable[str],
    cause: DeliveryCause,
    detail: str,
    *,
    records: Sequence[dict[str, Any]] = (),
    markers: Sequence[StoredArtifact] = (),
    waited: timedelta | None = None,
    timed_out: bool = False,
) -> Findings:
    """The findings a visit ends with: ``records``, then a section naming ``cause`` and ``detail`` for each other
    ``unlanded`` repository — opening, when the poll timed out, with the time waited and what was read."""
    named = {record["repo"] for record in records}
    every = linked((*records, *(unread_record(repo, cause, detail) for repo in unlanded if repo not in named)), markers)
    return Findings(every, timeout_opening(waited, every) if timed_out else "")


def unrouted_findings(
    repos: Iterable[str],
    cause: DeliveryCause,
    detail: str,
    *,
    markers: Sequence[StoredArtifact] = (),
    waited: timedelta | None = None,
    timed_out: bool = False,
) -> str:
    """The findings of a visit the turn ended for its action: with no repository known, one section stands for the
    visit."""
    named = tuple(repos) or ("every repository of this visit",)
    return visit_findings(named, cause, detail, markers=markers, waited=waited, timed_out=timed_out).render()


def _waited(span: timedelta) -> str:
    seconds = int(span.total_seconds())
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def timeout_opening(waited: timedelta | None, records: Iterable[dict[str, Any]]) -> str:
    """What a poll timeout's findings open with: the time waited, then only what was read — ``No check failed``
    when every unlanded repository's checks were read and none is red, else which are red or which were not read —
    then each unfinished check."""
    unlanded = [record for record in records if "cause" in record]
    red = [
        f"{record['repo']}: {check['name']}"
        for record in unlanded
        for check in record.get("checks") or ()
        if check.get("failed") or record["decision"] in {FAILED, INHERITED_FAILURE}
    ]
    unread = [record["repo"] for record in unlanded if record.get("checks") is None]
    unfinished = [
        f"{record['repo']}: {check['name']}"
        for record in unlanded
        for check in [*(record.get("checks") or ()), *record.get("others", ())]
        if check.get("unfinished")
    ]
    lines = [f"The poll timed out after waiting {_waited(waited)}." if waited is not None else "The poll timed out."]
    if red:
        lines.append(f"Red checks: {', '.join(red)}.")
    if unread:
        lines.append(f"No check state was read for: {', '.join(unread)}.")
    if not red and not unread:
        lines.append("No check failed.")
    lines.extend(
        f"Required, not reported: {record['repo']}: {name}"
        for record in unlanded
        for name in record.get("unreported", ())
    )
    lines.extend(f"Unfinished: {line}" for line in unfinished)
    return "\n".join(lines)


@domain_model
@dataclass(frozen=True)
class Findings:
    """The ``delivery-findings`` marker body — plain markdown a resolve worker reads, not JSON — opening with
    ``opening`` when the visit's end has something to say about all of it."""

    records: tuple[dict[str, Any], ...]
    opening: str = ""

    def render(self) -> str:
        body = (
            "\n\n".join(_Section.of(record).render() for record in self.records)
            if self.records
            else "No check state was read by the pass that ended this visit."
        )
        return f"{self.opening}\n\n{body}" if self.opening else body


@domain_model
@dataclass(frozen=True)
class _Section:
    """One repo's section: a header, its cause and the forge's answer when unlanded, a label, and one line per
    check."""

    record: dict[str, Any]

    label: ClassVar[str] = "Checks:"

    @classmethod
    def of(cls, record: dict[str, Any]) -> _Section:
        sections: dict[str, type[_Section]] = {
            FAILED: _Failed,
            INHERITED_FAILURE: _InheritedFailed,
            FOREIGN: _ForeignHead,
            LANDED_RECORD: _Landed,
            CONFLICT_RECORD: _Conflicted,
            REFUSED_RECORD: _Refused,
            ESCALATED_RECORD: _Escalated,
        }
        return sections.get(record["decision"], _Checks)(record)

    def rows(self) -> Iterator[str]:
        raise NotImplementedError

    def heading(self) -> str:
        return self.label

    def render(self) -> str:
        header = f"## {self.record['repo']}"
        if "number" in self.record:
            header += f"#{self.record['number']} — {self.record['url']}"
        cause = [f"Cause: `{self.record['cause']}`"] if "cause" in self.record else []
        answer = [f"Forge answer: {' '.join(str(self.record['answer']).split())}"] if self.record.get("answer") else []
        methods = (
            [f"Allowed merge methods: {self.record['allowed_methods']}"] if "allowed_methods" in self.record else []
        )
        return "\n".join([header, *cause, *answer, self.heading(), *self.rows(), *methods])


def _check_line(check: dict[str, Any]) -> str:
    line = f"  - {check['name']}: {check['conclusion']}"
    if check.get("details_url"):
        line += f" — {check['details_url']}"
    if check.get("unfinished"):
        line += " — unfinished when the visit ended"
    return line


class _Checks(_Section):
    def rows(self) -> Iterator[str]:
        if self.record.get("detail"):
            yield f"  {self.record['detail']}"
        checks = self.record["checks"]
        if checks is None:
            yield "  checks not read"
        elif not checks:
            yield "  no checks reported"
        else:
            yield from (_check_line(check) for check in checks)
        yield from (f"  - {name}: required, not reported" for name in self.record.get("unreported", ()))


class _Landed(_Checks):
    def heading(self) -> str:
        return f"Landed at {self.record['revision']}:"


class _Conflicted(_Section):
    label = "Conflict:"

    def rows(self) -> Iterator[str]:
        yield f"  {self.record['detail']}"
        if self.record.get("merge_commits"):
            yield f"  merge commits on the branch: {', '.join(self.record['merge_commits'])}"


class _Refused(_Section):
    label = "Merge refused:"

    def rows(self) -> Iterator[str]:
        yield f"  {self.record['detail']}"


class _Escalated(_Section):
    label = "Needs a person:"

    def rows(self) -> Iterator[str]:
        yield f"  {self.record['escalation']}: {self.record['detail']}"


class _Failed(_Section):
    label = "CI check failures:"

    def rows(self) -> Iterator[str]:
        for check in self.record["checks"]:
            yield f"  - {check['name']}: {check['conclusion']} — {check['details_url']}"
            base_red = check.get("base_red")
            if base_red is True:
                yield f"    base branch: also failing {check['name']} — not this change"
            elif base_red is False:
                yield f"    base branch: {check['name']} is clean — this change broke CI"
        yield from (_check_line(check) for check in self.record.get("others", ()))


class _InheritedFailed(_Section):
    label = "Inherited from the base (not this change):"

    def rows(self) -> Iterator[str]:
        for check in self.record["checks"]:
            yield f"  - {check['name']}: {check['conclusion']} — {check['details_url']}"
            yield f"    identity: repo {check['repo']} · check {check['name']} · head {check['head_sha']}"
            if "signature" in check:
                yield f"    re-run signature: {check['signature']}"
        yield from (_check_line(check) for check in self.record.get("others", ()))
        yield f"  base branch: {self.record['base_branch']}"


class _ForeignHead(_Section):
    label = "The PR head could not be admitted as submitted work or a proven automatic update (not a CI failure):"

    def rows(self) -> Iterator[str]:
        yield f"  submitted commit: {self.record['submitted']}"
        yield f"  live head: {self.record['head']}"
        for offender in self.record["offenders"]:
            yield f"  - {offender}"
