"""Run each repository's landing policy in its project's landing order and combine their answers.

``delivery-findings`` is written once, by the pass that ends the visit: a hub artifact keeps its first write per
epoch, so a waiting pass writes none — the ``pending`` answer of a visit's final pass aside, which ends it, and
whose findings open with the time it waited and what it read of the checks."""

from __future__ import annotations

from dataclasses import replace

from blizzard.hub.delivery.actions.landing.combine import (
    FAILURE,
    FINDINGS_NAME,
    combine,
    in_landing_order,
    refuses_before_checks,
)
from blizzard.hub.delivery.actions.landing.findings import (
    INHERITED_FAILURE,
    DeliveryCause,
    Findings,
    linked,
    timeout_opening,
    unread_record,
)
from blizzard.hub.delivery.actions.landing.policy import POLICIES, WATCHERS
from blizzard.hub.delivery.actions.landing.repo import (
    PENDING,
    Admitted,
    ForgeEscalation,
    Landed,
    LandingFenced,
    LandingRun,
    NeedsFreshReview,
    NotRecorded,
    RepoLanding,
    RepoState,
    Waiting,
    escalation_cause,
)
from blizzard.hub.domain.actions.effects import IEffectSink, Pass
from blizzard.hub.domain.actions.visit import Visit
from blizzard.hub.domain.chunk.pr_markers import latest_pr_marker, reopen_marker_content, reopen_marker_name
from blizzard.hub.domain.config.repositories import RepositoryId
from blizzard.hub.domain.graph.actions import LAND, LANDED
from blizzard.hub.forge.landing import ForgeUnavailable, VisitForges


class Land:
    spec = LAND

    async def take(self, visit: Visit, forges: VisitForges, effects: IEffectSink) -> Pass:
        run = LandingRun(visit, effects)
        answer = await self._answer(run, forges)
        return await self._end_visit(run, answer) if visit.ends_with(answer) else answer

    async def _answer(self, run: LandingRun, forges: VisitForges) -> Pass:
        try:
            return await self._land(run, forges)
        except NotRecorded as exc:
            run.say(f"marker write failed: {exc}")
            run.end(DeliveryCause.LAND_ERROR, f"a marker was not recorded: {exc}")
            return run.answer(FAILURE)
        except LandingFenced as exc:
            run.say(f"the chunk moved on while it landed: {exc}; no other repository is touched")
            run.end(DeliveryCause.LAND_ERROR, f"the chunk moved on while it landed: {exc}")
            return run.answer(FAILURE)
        except ForgeEscalation as exc:
            run.say(f"escalated to a person: {exc}")
            run.end(escalation_cause(exc.escalation), exc.escalation.detail)
            return run.escalate(exc.escalation)
        except ForgeUnavailable as exc:
            run.hold(exc)
            run.say(f"the forge did not answer: {exc}; re-polling")
            run.end(DeliveryCause.FORGE_SILENT, str(exc))
            return run.answer(PENDING)

    @staticmethod
    def _findings(run: LandingRun, answer: Pass) -> Findings:
        """The visit's findings: a section for every repository it stepped, one naming the visit's own cause for each
        submitted, unfinished one it never stepped, and — when the poll timed out — what the wait read."""
        visit = run.visit
        finished = visit.finished_repos()
        cause, detail = run.visit_cause()
        unstepped = tuple(
            unread_record(repo, cause, detail)
            for repo in visit.resolution.qualified
            if repo not in finished and repo not in run.records
        )
        records = linked((*run.visit_records(), *unstepped), visit.markers)
        if not visit.times_out(answer):
            return Findings(records)
        waited = visit.now - visit.pending_since if visit.pending_since is not None else None
        return Findings(records, timeout_opening(waited, records))

    async def _end_visit(self, run: LandingRun, answer: Pass) -> Pass:
        """Write the visit's findings, and name in its log what earlier passes of the visit landed."""
        try:
            await run.post(FINDINGS_NAME, self._findings(run, answer).render())
        except NotRecorded as exc:
            run.say(f"delivery-findings write failed: {exc}")
            # A repair worker reads a failure's findings, so unwritten ones fail the visit; any other answer stands.
            if answer.choice in {FAILURE, INHERITED_FAILURE}:
                answer = replace(answer, choice=FAILURE)
        earlier = tuple(f"{repo} landed at {revision}" for repo, revision in run.visit.visit_landings().items())
        return replace(answer, log=(*earlier, *run.log))

    @staticmethod
    def _repos(run: LandingRun, forges: VisitForges) -> list[RepoLanding]:
        visit = run.visit
        rows, resolution = visit.git_commits.rows, visit.resolution
        return [
            RepoLanding(
                run=run,
                repo=resolution.qualified[index],
                branch=row.data.partition(":")[0],
                commit=row.data.partition(":")[2],
                record=resolution.targets[index],
                forge=forges[RepositoryId(resolution.targets[index].record)],
                forge_label=resolution.forge_of(resolution.targets[index]).label,
            )
            for index, row in enumerate(rows)
            if RepositoryId(resolution.targets[index].record) in forges
        ]

    async def _land(self, run: LandingRun, forges: VisitForges) -> Pass:
        if not run.visit.git_commits.rows:
            run.say("no code to land: this chunk submitted no git commits")
            return run.answer(LANDED)
        finished = run.visit.finished_repos()
        no_code = run.visit.no_code_repos()
        unlanded = in_landing_order(repo for repo in self._repos(run, forges) if repo.repo not in finished)
        if not unlanded:
            if no_code:
                run.say(f"no code to land: {', '.join(sorted(no_code))} already resolved")
            return run.answer(LANDED)
        first = unlanded[0]
        if run.visit.watched_repo() == RepositoryId(first.record.record):
            state = await WATCHERS[first.record.landing_policy].watch(first)
            if isinstance(state, NeedsFreshReview):
                marker = latest_pr_marker(run.visit.markers, first.repo)
                assert marker is not None
                await run.post(reopen_marker_name(first.repo, marker), reopen_marker_content())
                return run.answer(PENDING)
            run.note(first.repo, state)
            if not isinstance(state, Landed):
                return await combine(run, [(first, state)])
            await run.settle(first, state)
            unlanded = unlanded[1:]
            if len(forges) < len(run.visit.resolution.targets):
                return run.answer(PENDING)
        gated = [(repo, await POLICIES[repo.record.landing_policy].step(repo)) for repo in unlanded]
        # A head refused anywhere fires nothing in any other repository.
        refused = any(refuses_before_checks(state) for _, state in gated)
        stepped: list[tuple[RepoLanding, RepoState]] = []
        for repo, state in gated:
            if isinstance(state, Admitted):
                state = Waiting("not stepped past its gate", DeliveryCause.HELD) if refused else await state.proceed()
            run.note(repo.repo, state)
            stepped.append((repo, state))
        return await combine(run, stepped)
