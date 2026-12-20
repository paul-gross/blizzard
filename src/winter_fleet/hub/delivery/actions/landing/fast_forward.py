"""Prove a revision's checks before advancing the base without a change request."""

from __future__ import annotations

from dataclasses import replace
from functools import partial

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.delivery.actions.landing.base_merge import contributes_only_base_change
from winter_fleet.hub.delivery.actions.landing.checks import (
    eligibility,
    explain_final_wait,
    failed_checks,
    read_verdict,
)
from winter_fleet.hub.delivery.actions.landing.findings import FOREIGN, WAIT, DeliveryCause
from winter_fleet.hub.delivery.actions.landing.head_gate import gate_head
from winter_fleet.hub.delivery.actions.landing.no_code_proof import at_base_branch, proves_no_code, record_no_code
from winter_fleet.hub.delivery.actions.landing.repo import (
    Admitted,
    Conflict,
    Failure,
    ForgeEscalation,
    Landed,
    LandedRevisionUnknown,
    NeedsPerson,
    Ready,
    RepoLanding,
    RepoState,
    Waiting,
)
from winter_fleet.hub.domain.actions.effects import ActionEscalation, MissingCapability
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.repositories import RepositoryId
from winter_fleet.hub.forge.landing import ComparisonStatus, ForgeNotFound, ForgeRejected, ForgeUnavailable

_CREATED = crashpoint("policy.after-create-ref.before-merge-into", "landing branch created before candidate merge")
_CANDIDATE = crashpoint("policy.after-merge-into.before-advance", "candidate created before base advance")
_ADVANCED = crashpoint("policy.after-advance.before-marker", "base advanced before landing record")
_RECORDED = crashpoint("policy.after-marker.before-delete-ref", "landing recorded before candidate cleanup")
_DIVERGED = frozenset({Capability.REFS_CREATE, Capability.REFS_DELETE, Capability.BRANCHES_MERGE})


def _person(repo: RepoLanding, cause: EscalationCause, detail: str) -> NeedsPerson:
    return NeedsPerson(ActionEscalation(cause, f"{repo.repo} on forge {repo.forge_label}: {detail}"))


def _intent(repo: RepoLanding, candidate: str = "") -> str:
    return f"fast-forward-candidate/{repo.repo}/{candidate}"


async def _holds(repo: RepoLanding, ancestor: str, descendant: str) -> bool | None:
    comparison = await repo.compare(ancestor, descendant)
    if comparison is None:
        return None
    return comparison.status in {ComparisonStatus.IDENTICAL, ComparisonStatus.AHEAD}


async def _candidate_proven(repo: RepoLanding, base: str, head: str, candidate: str) -> bool | None:
    """A single base-first merge of exactly the gated work, including its content."""
    merged = await repo.compare(base, candidate)
    work = await repo.compare(base, head)
    if merged is None or work is None or work.merge_base is None:
        return None
    base_side = await repo.compare(work.merge_base, base)
    if base_side is None:
        return None
    if merged.commits_truncated:
        return None
    commit = next((item for item in merged.commits if item.revision == candidate), None)
    return (
        commit is not None and commit.parents == (base, head) and contributes_only_base_change(merged, work, base_side)
    )


async def cleanup(repo: RepoLanding, revision: str) -> None:
    """Best-effort cleanup only after the landing effect is durable, and only of that candidate."""
    _RECORDED.reached()
    if Capability.REFS_DELETE not in repo.forge.offered:
        return
    branch = f"{repo.branch}-landing"
    try:
        if await repo.ask(repo.forge.refs.branch_tip(branch)) == revision:
            await repo.ask(repo.forge.refs.delete_ref(branch))
    except (ForgeEscalation, ForgeRejected, ForgeNotFound, ForgeUnavailable) as exc:
        repo.run.say(f"{repo.repo}: could not clean up {branch}: {exc}")


class FastForward:
    async def step(self, repo: RepoLanding) -> RepoState | Admitted:
        try:
            if at_base_branch(repo) and await proves_no_code(repo):
                return Admitted(lambda: self._held(repo))
            head = await repo.ask(repo.forge.refs.branch_tip(repo.branch))
            if head is None:
                return Waiting(f"{repo.repo}:{repo.branch} has no readable tip", DeliveryCause.MERGE_UNDECIDED)
            gate = await gate_head(repo, head)
            if not gate.admitted():
                finding = {
                    "repo": repo.repo,
                    "number": "-",
                    "url": repo.branch,
                    "decision": FOREIGN,
                    "submitted": repo.commit,
                    "head": head,
                    "offenders": gate.offenders,
                }
                return Failure((finding,), DeliveryCause.FOREIGN_HEAD, foreign_head=True)
            return Admitted(lambda: self._prepare(repo, head))
        except ForgeEscalation as exc:
            return NeedsPerson(exc.escalation)
        except ForgeUnavailable as exc:
            repo.run.hold(exc)
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)

    async def _held(self, repo: RepoLanding) -> RepoState:
        return await record_no_code(repo)

    async def _prepare(self, repo: RepoLanding, head: str) -> RepoState:
        state = await self._prepared(repo, head)
        if isinstance(state, Waiting) and repo.run.visit.final_pass:
            return await explain_final_wait(repo, state, head)
        return state

    async def _prepared(self, repo: RepoLanding, head: str) -> RepoState:
        try:
            return await self._candidate(repo, head)
        except ForgeEscalation as exc:
            return NeedsPerson(exc.escalation)
        except ForgeUnavailable as exc:
            repo.run.hold(exc)
            return Waiting(str(exc), DeliveryCause.FORGE_SILENT)
        except (ForgeRejected, ForgeNotFound, LandedRevisionUnknown) as exc:
            if isinstance(exc, ForgeRejected) and exc.reason == ForgeRejected.PROTECTED:
                return _person(repo, EscalationCause.BRANCH_PROTECTED, f"branch {repo.branch}-landing: {exc}")
            if isinstance(exc, ForgeRejected) and exc.reason == ForgeRejected.CONFLICT:
                return Conflict(
                    f"{repo.repo}: candidate merge conflicts", DeliveryCause.MERGE_CONFLICT, answer=str(exc)
                )
            return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))

    async def _candidate(self, repo: RepoLanding, head: str) -> RepoState:
        base = await repo.base_tip()
        # The intent is written only after proof, before advancing. A later base may have moved past it.
        for marker in reversed(repo.run.visit.markers):
            if marker.name.startswith(_intent(repo)):
                recovered = await _holds(repo, marker.data, base)
                if recovered is None:
                    return Waiting(
                        f"{repo.repo}: candidate recovery comparison not readable", DeliveryCause.MERGE_UNDECIDED
                    )
                if recovered:
                    return Landed(marker.data, partial(cleanup, repo, marker.data))
        comparison = await repo.compare(base, head)
        if comparison is None:
            return Waiting(f"{repo.repo}: cannot compare base and work", DeliveryCause.MERGE_UNDECIDED)
        if comparison.status in {ComparisonStatus.IDENTICAL, ComparisonStatus.BEHIND}:
            # Containment is not a landing: nothing advances, so only the no-code evidence is written.
            if await proves_no_code(repo, head, gated=True):
                return await record_no_code(repo)
            return Waiting(f"{repo.repo}: cannot prove the base already holds the work", DeliveryCause.MERGE_UNDECIDED)
        candidate = head
        if comparison.status is ComparisonStatus.DIVERGED:
            missing = _DIVERGED - repo.forge.offered
            if missing:
                reason = MissingCapability.of(RepositoryId(repo.record.record), missing)
                detail = f"diverged landing needs {', '.join(reason.capabilities)}"
                return NeedsPerson(
                    ActionEscalation(
                        EscalationCause.FORGE_CAPABILITY_MISSING,
                        f"{repo.repo} on forge {repo.forge_label}: {detail}",
                        reason,
                    )
                )
            branch = f"{repo.branch}-landing"
            tip = await repo.ask(repo.forge.refs.branch_tip(branch))
            if tip is not None:
                proven = await _candidate_proven(repo, base, head, tip)
                if proven is None:
                    return Waiting(f"{repo.repo}: candidate proof not readable", DeliveryCause.MERGE_UNDECIDED)
                if not proven:
                    await repo.ask(repo.forge.refs.delete_ref(branch))
                    tip = None
            if tip is None:
                await repo.ask(repo.forge.refs.create_ref(branch, base))
                _CREATED.reached()
                try:
                    tip = await repo.ask(repo.forge.refs.merge_into(branch, head, f"blizzard: land {repo.repo}"))
                except ForgeRejected as exc:
                    if exc.reason == ForgeRejected.CONFLICT:
                        await repo.ask(repo.forge.refs.delete_ref(branch))
                    raise
                if tip is None:
                    tip = await repo.ask(repo.forge.refs.branch_tip(branch))
                _CANDIDATE.reached()
            if tip is None:
                return Waiting(f"{repo.repo}: candidate not readable", DeliveryCause.MERGE_UNDECIDED)
            proven = await _candidate_proven(repo, base, head, tip)
            if proven is not True:
                return Waiting(f"{repo.repo}: candidate merge could not be proven", DeliveryCause.MERGE_UNDECIDED)
            candidate = tip
        verdict = await read_verdict(repo, candidate)
        identity = {"repo": repo.repo, "number": "-", "url": repo.branch}
        if verdict.failing:
            base_verdict = await read_verdict(repo, base)
            return await failed_checks(
                repo,
                candidate,
                verdict,
                verdict.failure_rows(base_verdict),
                identity,
            )
        findings = None if verdict.checks is None else {**identity, "decision": WAIT, "checks": verdict.rows()}
        eligible = await eligibility(repo, candidate, verdict)
        if isinstance(eligible, NeedsPerson):
            return eligible
        if isinstance(eligible, Waiting):
            return replace(eligible, findings=findings)
        if not eligible:
            return Waiting(f"{repo.repo}: candidate checks not green", DeliveryCause.CHECKS_PENDING, findings)

        async def advance() -> Landed | Waiting | NeedsPerson:
            await repo.run.post(_intent(repo, candidate), candidate)
            try:
                await repo.ask(repo.forge.refs.advance_ref(repo.base_branch, base, candidate))
                _ADVANCED.reached()
                return Landed(candidate, lambda: cleanup(repo, candidate))
            except ForgeEscalation as exc:
                return NeedsPerson(exc.escalation)
            except ForgeRejected as exc:
                if exc.reason == ForgeRejected.PROTECTED:
                    return _person(repo, EscalationCause.BRANCH_PROTECTED, f"branch {repo.base_branch}: {exc}")
                cause = (
                    DeliveryCause.BEHIND_BASE if exc.reason == ForgeRejected.STALE else DeliveryCause.MERGE_UNDECIDED
                )
                return Waiting(f"{repo.repo}: base advance refused", cause, answer=str(exc))
            except ForgeUnavailable as exc:
                repo.run.hold(exc)
                return Waiting(str(exc), DeliveryCause.FORGE_SILENT)

        return Ready(advance, findings)
