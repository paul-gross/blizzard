"""How every landing policy reads checks: where one repository's change routes, how its checks classify, and the
inherited-failure rule and its bounded re-runs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from blizzard.foundation.roles import domain_model
from blizzard.hub.delivery.actions.landing.findings import FAILED, INHERITED_FAILURE, WAIT, DeliveryCause
from blizzard.hub.delivery.actions.landing.repo import (
    Failure,
    ForgeEscalation,
    Inherited,
    NeedsPerson,
    NotRecorded,
    RepoLanding,
    RepoState,
    Waiting,
)
from blizzard.hub.domain.actions.check_observations import (
    DEFAULT_NO_CI_GRACE_SECONDS,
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
    BranchRules,
    Check,
    CheckOutcome,
    CheckSource,
    ForgeNotFound,
    ForgeRejected,
    ForgeUnavailable,
    Mergeability,
    RerunOutcome,
)

# Pure routing decisions: what to do with one repo after reading its live change.
PUSH = "push"  # mergeable — eligible for the merge stage
LANDED = "landed"  # already merged, its landed revision known — recover it
UNLANDED = "unlanded"  # already merged, no read carries its landed revision — wait
UPDATE = "update"  # behind — bring it up to its base, then re-poll
BOUNCE = "bounce"  # conflicting — a real content conflict, kick back to build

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


def rerun_marker(repo: str, name: str, head_sha: str, ordinal: int) -> str:
    """The marker an inherited failure's ``ordinal``-th re-run, numbered from 1, was recorded under — one per (repo,
    check name, head sha, ordinal) — read back on a re-visit. The first carries no ordinal, so a marker written
    before re-runs were numbered reads as the first."""
    signature = f"{_RERUN_MARKER_PREFIX}{repo}/{name}/{head_sha}"
    return signature if ordinal == 1 else f"{signature}/{ordinal}"


def reruns_of(names: frozenset[str], repo: str, name: str, head_sha: str) -> int:
    """How many re-runs of ``repo``'s check ``name`` on ``head_sha`` the markers ``names`` record: the unbroken run of
    ordinals from 1."""
    count = 0
    while rerun_marker(repo, name, head_sha, count + 1) in names:
        count += 1
    return count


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
    seconds = repo.record.no_ci_grace_seconds
    grace = timedelta(seconds=DEFAULT_NO_CI_GRACE_SECONDS if seconds is None else seconds)
    decision = decide_eligibility(
        green=verdict.green,
        empty=verdict.checks == (),
        allow_no_ci=repo.record.allow_no_ci,
        markers=visit.markers,
        epoch=visit.epoch,
        repository=repo.record.record,
        sha=sha,
        now=visit.now,
        grace=grace,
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
        return NeedsPerson(missing_checks(repo.repo, repo.record.landing_policy, sha, decision.first, grace=grace))
    return Waiting(f"{repo.repo}: waiting for checks on {sha}", DeliveryCause.CHECKS_PENDING)


async def rerun_once(repo: RepoLanding, check: Check, head_sha: str, ordinal: int) -> RerunOutcome | None:
    """Ask the forge once to re-run ``check``, then record its ``ordinal``-th marker when it accepted. The forge's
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
        await repo.run.post(rerun_marker(repo.repo, check.name, head_sha, ordinal), head_sha)
    except NotRecorded as exc:
        repo.run.say(f"re-run signature marker write failed (non-fatal): {exc}")
    return RerunOutcome.ACCEPTED


async def failed_checks(
    repo: RepoLanding, head: str, verdict: Verdict, checks: list[dict[str, Any]], identity: dict[str, Any]
) -> RepoState:
    """Route owned failures and rerun inherited failures up to the node's ``ci_reruns`` times per head, independent of
    how the revision lands. An inherited failure waits for every check on the head to conclude before it is re-run or
    charged."""
    run = repo.run
    others = [row for row in verdict.rows() if not row["failed"]]
    owned = {**identity, "decision": FAILED, "checks": checks, "others": others}
    judged = {**identity, "decision": WAIT, "checks": verdict.rows()}
    if not all(inherited(check["base_red"]) for check in checks):
        run.say(f"{repo.repo} has a terminal CI check failure — will not re-poll")
        return Failure((owned,), DeliveryCause.CHECK_FAILED)
    if verdict.pending:
        run.say(f"{repo.repo}'s failing checks are inherited from the base — a check is still running; re-polling")
        return Waiting(
            f"{repo.repo}'s inherited failures wait for the run to finish", DeliveryCause.CHECK_INHERITED, judged
        )
    failing = verdict.failing
    names = run.visit.marker_names()
    reruns = {check.name: reruns_of(names, repo.repo, check.name, head) for check in failing}
    unsigned = [
        check
        for check in failing
        if Capability.CHECKS_RERUN in repo.forge.offered
        and check.source is CheckSource.CHECK_RUN
        and reruns[check.name] < run.visit.node.ci_reruns
    ]
    if unsigned:
        outcomes = [await rerun_once(repo, check, head, reruns[check.name] + 1) for check in unsigned]
        if RerunOutcome.REFUSED in outcomes:
            run.say(f"{repo.repo}'s failing checks could not be re-run — will not re-poll")
            return Failure((owned,), DeliveryCause.CHECK_INHERITED)
        if RerunOutcome.RUN_IN_PROGRESS in outcomes:
            run.say(f"{repo.repo}'s run is still going — the re-run waits; re-polling")
            return Waiting(
                f"{repo.repo}'s inherited failures wait for the run to finish", DeliveryCause.CHECK_INHERITED, judged
            )
        run.say(f"{repo.repo}'s failing checks are inherited from the base — re-requested; re-polling")
        return Waiting(f"{repo.repo}'s inherited failures re-run", DeliveryCause.CHECK_INHERITED, judged)
    rows = [
        {
            "name": check.name,
            "conclusion": check.detail,
            "details_url": check.details_url,
            "repo": repo.repo,
            "head_sha": head,
            **(
                {"signature": rerun_marker(repo.repo, check.name, head, reruns[check.name])}
                if check.source is CheckSource.CHECK_RUN and reruns[check.name] > 0
                else {}
            ),
        }
        for check in failing
    ]
    run.say(f"{repo.repo}'s failing checks are inherited from the base — repair the base")
    record = {**identity, "decision": INHERITED_FAILURE, "base_branch": repo.base_branch, "checks": rows}
    return Inherited(({**record, "others": others},))


async def branch_rules(repo: RepoLanding) -> BranchRules | None:
    """The base branch's rules, read only to explain an answer; ``None`` on any failure of the read, a refused
    credential included — it never changes an outcome."""
    try:
        return await repo.ask(repo.forge.refs.branch_rules(repo.base_branch))
    except ForgeUnavailable as exc:
        repo.run.hold(exc)
        return None
    except (ForgeEscalation, ForgeRejected, ForgeNotFound):
        return None


async def explain_final_wait(repo: RepoLanding, state: Waiting, ref: str | None) -> Waiting:
    """``state`` as the final pass leaves it: its checks read at ``ref`` when the pass had not read them, and the base
    branch's required checks that never reported named — the cause turns to ``branch-rule/required-check`` when they
    are all the wait is on, else they are listed beside the checks still pending."""
    record: dict[str, Any] = {"repo": repo.repo, "decision": WAIT, "checks": None, **(state.findings or {})}
    if record.get("checks") is None and ref is not None:
        try:
            verdict = await read_verdict(repo, ref)
        except ForgeEscalation:
            verdict = Verdict(None)
        if verdict.checks is not None:
            record["checks"] = verdict.rows()
    if state.cause is not DeliveryCause.CHECKS_PENDING or record.get("checks") is None:
        return replace(state, findings=record)
    rules = await branch_rules(repo)
    reported = {check["name"] for check in record["checks"]}
    unreported = [name for name in (rules.required_checks or ()) if name not in reported] if rules else []
    if not unreported:
        return replace(state, findings=record)
    record["unreported"] = unreported
    if any(check["unfinished"] for check in record["checks"]):
        return replace(state, findings=record)
    return replace(state, cause=DeliveryCause.BRANCH_RULE_REQUIRED_CHECK, findings=record)
