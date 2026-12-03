"""How every landing policy reads checks: where one repository's change routes, how its checks classify, the
inherited-failure rule and its one-time re-run, and the ``delivery-findings`` a visit ends with."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, ClassVar

from blizzard.foundation.roles import domain_model
from blizzard.hub.delivery.actions.landing.repo import (
    CONFLICT_RECORD,
    LANDED_RECORD,
    Failure,
    Inherited,
    NeedsPerson,
    NotRecorded,
    RepoLanding,
    RepoState,
    Waiting,
)
from blizzard.hub.domain.actions.check_observations import (
    Eligibility,
    marker_content,
    marker_name,
    missing_checks,
    overtaken_by_checks,
    superseded_name,
)
from blizzard.hub.domain.actions.check_observations import (
    eligibility as decide_eligibility,
)
from blizzard.hub.domain.config.capabilities import Capability
from blizzard.hub.forge.landing import (
    Check,
    CheckOutcome,
    CheckSource,
    ForgeNotFound,
    ForgeRejected,
    ForgeUnavailable,
    Mergeability,
    RerunOutcome,
)

# Pure routing decisions (what to do with one repo after reading its live change).
PUSH = "push"  # mergeable — eligible for the merge stage
LANDED = "landed"  # already merged, its landed revision known — recover it
UNLANDED = "unlanded"  # already merged, no read carries its landed revision — wait
WAIT = "wait"  # pending / draft / required-checks-not-green / … — re-poll, no side effect
UPDATE = "update"  # behind — bring it up to its base, then re-poll
BOUNCE = "bounce"  # conflicting — a real content conflict, kick back to build
FAILED = "failed"  # a check completed with a failing outcome — never re-poll
FOREIGN = "foreign-head"  # the change's head is not admitted as submitted work or a proven automatic update
# A findings record's decision when every failing check is inherited — the answer's own name.
INHERITED_FAILURE = "inherited-failure"

_GREEN_OUTCOMES = {CheckOutcome.PASSED, CheckOutcome.NEUTRAL}

#: Mergeabilities whose merge eligibility needs a live check verdict, not the mergeability alone.
CI_WATCH_STATES = {Mergeability.MERGEABLE, Mergeability.BLOCKED}


@domain_model
@dataclass(frozen=True)
class Verdict:
    """One ref's live checks, classified. ``None`` is a degraded read — it waits, exactly like a still-running
    one."""

    checks: tuple[Check, ...] | None

    @property
    def failing(self) -> list[Check]:  # ast-grep-ignore: bzh:property-delegates
        return [check for check in self.checks or () if check.outcome is CheckOutcome.FAILED]

    @property
    def pending(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        """Whether some check on this ref has not concluded."""
        return any(check.outcome is CheckOutcome.PENDING for check in self.checks or ())

    @property
    def decision(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        return FAILED if self.failing else WAIT

    @property
    def green(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        """The merge-eligibility bar: at least one check, and every one of them passed or neutral — a degraded
        or empty read is never green."""
        return bool(self.checks) and all(check.outcome in _GREEN_OUTCOMES for check in self.checks or ())

    def red(self, name: str, source: CheckSource = CheckSource.CHECK_RUN) -> bool | None:
        """Whether this ref's own check named ``name`` failed — ``None`` on a degraded read, ``False`` when read
        but carrying no failed check of that name."""
        if self.checks is None:
            return None
        for check in self.checks:
            if check.name == name and check.source is source:
                return check.outcome is CheckOutcome.FAILED
        return False

    def failure_rows(self, base: Verdict) -> list[dict[str, Any]]:
        return [
            {
                "name": check.name,
                "conclusion": check.detail,
                "details_url": check.details_url,
                "base_red": base.red(check.name, check.source),
            }
            for check in self.failing
        ]

    def rows(self) -> list[dict[str, Any]]:
        """Every check on the ref, failing ones first; ``unfinished`` marks one that has not concluded."""
        return [
            {
                "name": check.name,
                "conclusion": check.detail,
                "details_url": check.details_url,
                "failed": check.outcome is CheckOutcome.FAILED,
                "unfinished": check.outcome is CheckOutcome.PENDING,
            }
            for check in sorted(self.checks or (), key=lambda check: check.outcome is not CheckOutcome.FAILED)
        ]


@domain_model
@dataclass(frozen=True)
class Route:
    """Where one repo goes, from its change's live state. Owns the whole landing decision: a merged change lands
    on its landed revision (or waits for one) and never needs a verdict; conflicting/behind, or a head the
    repository's landing method cannot land, never need one either — the unlandable head bounces as a conflict; a
    mergeable or blocked head pushes only on a green verdict or an empty read admitted by the repo's empty-check
    policy, else waits. It also answers which async reads are worth making."""

    mergeability: Mergeability
    merged: bool = False
    landed_revision: str | None = None
    verdict: Verdict | None = None
    admitted_empty: bool = False
    #: The repository's landing method cannot land the head (:meth:`LandingOptions.cannot_land`).
    unlandable: bool = False

    @property
    def reads_verdict(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        """Whether the change's checks are worth reading — only for the states merge eligibility turns on, and
        never for a merged change."""
        return not self.merged and not self.unlandable and self.mergeability in CI_WATCH_STATES

    @property
    def asks_eligibility(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        """Whether the empty-check policy is asked: a read verdict that carries no checks."""
        return self.verdict is not None and self.verdict.checks == ()

    @property
    def decision(self) -> str:  # ast-grep-ignore: bzh:property-delegates
        if self.merged:
            return LANDED if self.landed_revision is not None else UNLANDED
        if self.mergeability is Mergeability.CONFLICTING or self.unlandable:
            return BOUNCE
        if self.mergeability is Mergeability.BEHIND:
            return UPDATE
        if self.mergeability in CI_WATCH_STATES:
            return PUSH if self.admitted_empty or (self.verdict is not None and self.verdict.green) else WAIT
        return WAIT


def inherited(base_red: bool | None) -> bool:
    """Whether a head-failing check is inherited from the base, given the base's own reading of that same
    check name; a degraded base read (``None``) is not inherited
    (``tests/component/hub/delivery/actions/test_land.py::test_a_degraded_base_read_charges_a_head_failure_to_the_chunk``)."""
    return base_red is True


_RERUN_MARKER_PREFIX = "ci-rerun/"


def rerun_marker(repo: str, name: str, head_sha: str) -> str:
    """The marker one inherited failure was re-run under — one per (repo, check name, head sha) — read back on a
    re-visit."""
    return f"{_RERUN_MARKER_PREFIX}{repo}/{name}/{head_sha}"


async def read_verdict(repo: RepoLanding, ref: str) -> Verdict:
    """``ref``'s checks, degrading to ``None`` on any read the forge refused or did not answer. A read finding
    checks supersedes the repository's empty observations, so a later timeout does not claim none appeared."""
    try:
        verdict = Verdict(await repo.ask(repo.forge.checks.checks(ref)))
    except (ForgeRejected, ForgeNotFound):
        return Verdict(None)
    except ForgeUnavailable as exc:
        repo.run.hold(exc)
        return Verdict(None)
    if verdict.checks:
        visit = repo.run.visit
        for sha in overtaken_by_checks(visit.markers, visit.epoch, repo.record.record):
            await repo.run.post(superseded_name(repo.record.record, sha), sha)
    return verdict


async def eligibility(repo: RepoLanding, sha: str, verdict: Verdict) -> bool | Waiting | NeedsPerson:
    """Apply the same empty-check policy to each landing candidate."""
    visit = repo.run.visit
    decision = decide_eligibility(
        green=verdict.green,
        empty=verdict.checks == (),
        allow_no_ci=repo.record.allow_no_ci,
        markers=visit.markers,
        epoch=visit.epoch,
        repository=repo.record.record,
        sha=sha,
        now=visit.now,
    )
    if decision.outcome is Eligibility.ELIGIBLE:
        return True
    if decision.outcome is Eligibility.INELIGIBLE:
        return False
    if decision.outcome is Eligibility.RECORD:
        await repo.run.post(
            marker_name(repo.record.record, sha), marker_content(repo.repo, repo.record.landing_policy, sha, visit.now)
        )
    if decision.outcome is Eligibility.ESCALATE:
        assert decision.first is not None
        return NeedsPerson(missing_checks(repo.repo, repo.record.landing_policy, sha, decision.first))
    return Waiting(f"{repo.repo}: waiting for checks on {sha}")


async def rerun_once(repo: RepoLanding, check: Check, head_sha: str) -> RerunOutcome | None:
    """Ask the forge once to re-run ``check``, then record its signature marker when it accepted. The forge's
    outcome; ``None`` when it did not answer (pinned by
    ``tests/component/hub/delivery/actions/test_land.py::test_a_refused_re_run_writes_no_rerun_marker_and_routes_failure``).
    A refusal is logged with the forge's own status and message."""
    try:
        rerun = await repo.ask(repo.forge.checks.rerun_check(check.id))
    except (ForgeRejected, ForgeNotFound) as exc:
        repo.run.say(f"{repo.repo}'s re-run of {check.name} was refused: {exc}")
        return RerunOutcome.REFUSED
    except ForgeUnavailable as exc:
        repo.run.hold(exc)
        return None
    if rerun.outcome is not RerunOutcome.ACCEPTED:
        repo.run.say(f"{repo.repo}'s re-run of {check.name} was {rerun.outcome}: {rerun.detail}")
        return rerun.outcome
    try:
        await repo.run.post(rerun_marker(repo.repo, check.name, head_sha), head_sha)
    except NotRecorded as exc:
        repo.run.say(f"re-run signature marker write failed (non-fatal): {exc}")
    return RerunOutcome.ACCEPTED


async def failed_checks(
    repo: RepoLanding, head: str, verdict: Verdict, checks: list[dict[str, Any]], identity: dict[str, Any]
) -> RepoState:
    """Route owned failures and rerun inherited failures once, independent of how the revision lands. An inherited
    failure waits for every check on the head to conclude before it is re-run or charged."""
    run = repo.run
    others = [row for row in verdict.rows() if not row["failed"]]
    owned = {**identity, "decision": FAILED, "checks": checks, "others": others}
    judged = {**identity, "decision": WAIT, "checks": verdict.rows()}
    if not all(inherited(check["base_red"]) for check in checks):
        run.say(f"{repo.repo} has a terminal CI check failure — will not re-poll")
        return Failure((owned,))
    if verdict.pending:
        run.say(f"{repo.repo}'s failing checks are inherited from the base — a check is still running; re-polling")
        return Waiting(f"{repo.repo}'s inherited failures wait for the run to finish", judged)
    failing = verdict.failing
    unsigned = [
        check
        for check in failing
        if Capability.CHECKS_RERUN in repo.forge.offered
        and check.source is CheckSource.CHECK_RUN
        and rerun_marker(repo.repo, check.name, head) not in run.visit.marker_names()
    ]
    if unsigned:
        outcomes = [await rerun_once(repo, check, head) for check in unsigned]
        if RerunOutcome.REFUSED in outcomes:
            run.say(f"{repo.repo}'s failing checks could not be re-run — will not re-poll")
            return Failure((owned,))
        if RerunOutcome.RUN_IN_PROGRESS in outcomes:
            run.say(f"{repo.repo}'s run is still going — the re-run waits; re-polling")
            return Waiting(f"{repo.repo}'s inherited failures wait for the run to finish", judged)
        run.say(f"{repo.repo}'s failing checks are inherited from the base — re-requested once; re-polling")
        return Waiting(f"{repo.repo}'s inherited failures re-run", judged)
    rows = [
        {
            "name": check.name,
            "conclusion": check.detail,
            "details_url": check.details_url,
            **(
                {"signature": rerun_marker(repo.repo, check.name, head)}
                if check.source is CheckSource.CHECK_RUN
                and rerun_marker(repo.repo, check.name, head) in run.visit.marker_names()
                else {}
            ),
        }
        for check in failing
    ]
    run.say(f"{repo.repo}'s failing checks are inherited from the base — repair the base")
    record = {**identity, "decision": INHERITED_FAILURE, "base_branch": repo.base_branch, "checks": rows}
    return Inherited(({**record, "others": others},))


@domain_model
@dataclass(frozen=True)
class Findings:
    """The ``delivery-findings`` marker body — plain markdown a resolve worker reads, not JSON. Each record
    carries ``repo``/``decision``, ``number``/``url`` when it has a change to name, and what its decision names."""

    records: tuple[dict[str, Any], ...]

    def render(self) -> str:
        if not self.records:
            return "No check state was read by the pass that ended this visit."
        return "\n\n".join(_Section.of(record).render() for record in self.records)


@domain_model
@dataclass(frozen=True)
class _Section:
    """One repo's section: a header, a label, and one line per check."""

    record: dict[str, Any]

    label: ClassVar[str] = "Checks:"

    @classmethod
    def of(cls, record: dict[str, Any]) -> _Section:
        if record["decision"] == FAILED:
            return _Failed(record)
        if record["decision"] == INHERITED_FAILURE:
            return _InheritedFailed(record)
        if record["decision"] == FOREIGN:
            return _ForeignHead(record)
        if record["decision"] == LANDED_RECORD:
            return _Landed(record)
        if record["decision"] == CONFLICT_RECORD:
            return _Conflicted(record)
        return _Checks(record)

    def rows(self) -> Iterator[str]:
        raise NotImplementedError

    def heading(self) -> str:
        return self.label

    def render(self) -> str:
        header = f"## {self.record['repo']}"
        if "number" in self.record:
            header += f"#{self.record['number']} — {self.record['url']}"
        methods = (
            [f"Allowed merge methods: {self.record['allowed_methods']}"] if "allowed_methods" in self.record else []
        )
        return "\n".join([header, self.heading(), *self.rows(), *methods])


def _check_line(check: dict[str, Any]) -> str:
    line = f"  - {check['name']}: {check['conclusion']}"
    if check.get("details_url"):
        line += f" — {check['details_url']}"
    if check.get("unfinished"):
        line += " — unfinished when the visit ended"
    return line


class _Checks(_Section):
    def rows(self) -> Iterator[str]:
        checks = self.record["checks"]
        if checks is None:
            yield "  checks not read"
        elif not checks:
            yield "  no checks reported"
        else:
            yield from (_check_line(check) for check in checks)


class _Landed(_Checks):
    def heading(self) -> str:
        return f"Landed at {self.record['revision']}:"


class _Conflicted(_Section):
    label = "Conflict:"

    def rows(self) -> Iterator[str]:
        yield f"  {self.record['detail']}"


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
