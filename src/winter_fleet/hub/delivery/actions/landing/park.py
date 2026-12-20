"""A change a person, rather than the hub, decides whether to merge."""

import json
from datetime import timedelta

from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.hub.delivery.actions.landing.findings import DeliveryCause
from winter_fleet.hub.delivery.actions.landing.merge_on_checks import pr_body, pr_title
from winter_fleet.hub.delivery.actions.landing.no_code_proof import proves_no_code, record_no_code
from winter_fleet.hub.delivery.actions.landing.repo import (
    Admitted,
    AwaitingMerge,
    ForgeEscalation,
    Landed,
    NeedsFreshReview,
    NeedsPerson,
    NoCode,
    NotRecorded,
    Ready,
    RepoLanding,
    RepoState,
    Waiting,
)
from winter_fleet.hub.domain.actions.effects import ActionEscalation
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.pr_markers import (
    AWAITING_MARKER,
    awaiting_marker_name,
    decode_pr_marker,
    latest_pr_marker,
    pr_marker_content,
    pr_marker_name,
    pr_marker_number,
)
from winter_fleet.hub.domain.config.capabilities import Capability
from winter_fleet.hub.domain.config.landing_policies import DEFAULT_PARK_TIMEOUT_HOURS
from winter_fleet.hub.forge.landing import (
    Change,
    ChangeListing,
    ChangeState,
    ForgeNotFound,
    ForgeRejected,
    ForgeUnavailable,
)

_OPEN = crashpoint("policy.after-open-change.before-marker", "a parked change is open without its marker")
_MERGED = crashpoint("policy.after-merged-read.before-marker", "a parked change is merged without its landing record")
_LIMIT = 100


class Park:
    async def step(self, repo: RepoLanding) -> RepoState | Admitted:
        marker, change, outcome = await self._assess(repo)
        if outcome is not None and not isinstance(outcome, NeedsFreshReview):
            if isinstance(outcome, AwaitingMerge):
                await self._awaiting_marker(repo, outcome.change)
            return outcome
        if isinstance(outcome, NeedsFreshReview):
            marker, change, outcome = await self._assess_unmarked(repo)
            if outcome is not None:
                return outcome
        if change is not None and change.state is ChangeState.MERGED:
            return await self._merged(repo, change, marker)

        async def proceed() -> RepoState:
            return Ready(lambda: self._land(repo, marker, change))

        return Admitted(proceed)

    async def watch(self, repo: RepoLanding) -> Landed | Waiting | NeedsPerson | AwaitingMerge | NeedsFreshReview:
        marker, change, outcome = await self._assess(repo)
        if outcome is not None:
            if isinstance(outcome, AwaitingMerge):
                await self._awaiting_marker(repo, outcome.change)
            return outcome
        assert change is not None
        if change.state is ChangeState.MERGED:
            return await self._merged(repo, change, marker)
        if change.state is ChangeState.CLOSED:
            return self._closed(repo, change)
        return await self._mark_open(repo, change, marker)

    async def _assess(
        self, repo: RepoLanding
    ) -> tuple[StoredArtifact | None, Change | None, Waiting | NeedsPerson | AwaitingMerge | NeedsFreshReview | None]:
        """Read an associated change, recovering a merge before considering optional no-code proof."""
        visit = repo.run.visit
        marker = latest_pr_marker(visit.markers, repo.repo)
        if marker is not None:
            number = pr_marker_number(marker)
            try:
                closed = await repo.ask(repo.forge.changes.recently_closed(repo.base_branch, _LIMIT))
                change = next((item for item in closed if item.number == number), None)
                if change is None and len(closed) == _LIMIT:
                    change = await repo.ask(repo.forge.changes.change(number))
                if change is None and marker.epoch != visit.epoch:
                    change = await repo.ask(repo.forge.changes.change(number))
            except (ForgeRejected, ForgeNotFound):
                return marker, None, self._waiting(repo, number, _marked_url(marker), marker)
            if change is None:
                return marker, None, self._waiting(repo, number, _marked_url(marker), marker)
            if change.state is ChangeState.CLOSED:
                if (change.closed_at is not None and change.closed_at < visit.first_turn_at) or (
                    change.closed_at is None and marker.epoch != visit.epoch
                ):
                    return marker, change, NeedsFreshReview()
                return marker, change, self._closed(repo, change)
            return marker, change, None
        return await self._assess_unmarked(repo)

    async def _assess_unmarked(self, repo: RepoLanding) -> tuple[None, Change | None, Waiting | None]:
        visit = repo.run.visit
        try:
            closed = await repo.ask(repo.forge.changes.changes(ChangeListing.CLOSED, repo.base_branch, repo.branch))
        except (ForgeRejected, ForgeNotFound) as exc:
            return None, None, Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))
        change = next(
            (
                item
                for item in closed
                if item.state is ChangeState.MERGED
                and item.closed_at is not None
                and item.closed_at >= visit.first_turn_at
            ),
            None,
        )
        return None, change, None

    async def _land(
        self, repo: RepoLanding, marker: StoredArtifact | None, change: Change | None
    ) -> Landed | Waiting | NeedsPerson | AwaitingMerge | NoCode:
        if change is None:
            try:
                if self._proof_offered(repo) and await proves_no_code(repo):
                    return await record_no_code(repo)
                found = await repo.ask(repo.forge.changes.changes(ChangeListing.OPEN, repo.base_branch, repo.branch))
                if found:
                    change = found[0]
                else:
                    change = await repo.ask(
                        repo.forge.changes.open_change(repo.branch, repo.base_branch, pr_title(repo), pr_body(repo))
                    )
                    _OPEN.reached()
            except (ForgeRejected, ForgeNotFound) as exc:
                return Waiting(str(exc), DeliveryCause.MERGE_UNDECIDED, answer=str(exc))
        if change.state is ChangeState.MERGED:
            return await self._merged(repo, change, marker)
        if change.state is ChangeState.CLOSED:
            return self._closed(repo, change)
        return await self._mark_open(repo, change, marker)

    async def _merged(
        self, repo: RepoLanding, change: Change, marker: StoredArtifact | None
    ) -> Landed | Waiting | NeedsPerson | AwaitingMerge:
        if change.base != repo.base_branch:
            outcome = self._waiting(repo, change.number, change.web_url, marker)
            if isinstance(outcome, AwaitingMerge):
                await self._awaiting_marker(repo, outcome.change)
            return outcome
        if change.merged_revision is None:
            return Waiting(f"{repo.repo}#{change.number} merged without a revision", DeliveryCause.MERGE_UNDECIDED)
        _MERGED.reached()
        return Landed(change.merged_revision, lambda: self._annotate(repo, change, marker))

    @staticmethod
    def _closed(repo: RepoLanding, change: Change) -> NeedsPerson:
        return NeedsPerson(
            ActionEscalation(EscalationCause.CHANGE_CLOSED, f"{repo.repo}#{change.number} closed without merging")
        )

    async def _mark_open(
        self, repo: RepoLanding, change: Change, marker: StoredArtifact | None
    ) -> Waiting | NeedsPerson | AwaitingMerge:
        if marker is None or marker.epoch != repo.run.visit.epoch:
            await repo.run.post(
                pr_marker_name(repo.repo, change.number),
                pr_marker_content(repo.repo, change.number, change.web_url),
            )
        await self._awaiting_marker(repo, change.number)
        return self._waiting(repo, change.number, change.web_url, marker)

    @staticmethod
    async def _awaiting_marker(repo: RepoLanding, number: int) -> None:
        visit = repo.run.visit
        for name in (awaiting_marker_name(repo.repo, number), AWAITING_MARKER):
            if not any(row.name == name and row.epoch == visit.epoch for row in visit.markers):
                await repo.run.post(name, "")

    @staticmethod
    def _proof_offered(repo: RepoLanding) -> bool:
        return {Capability.REFS_READ, Capability.COMPARE} <= repo.forge.offered

    async def _annotate(self, repo: RepoLanding, change: Change, marker: StoredArtifact | None) -> None:
        """The merged change's reference and changed-head evidence, each written best-effort after the landing."""
        visit = repo.run.visit
        steps: list[tuple[str, str]] = []
        if marker is None or marker.epoch != visit.epoch:
            steps.append(
                (
                    pr_marker_name(repo.repo, change.number),
                    pr_marker_content(repo.repo, change.number, change.web_url),
                )
            )
        for name in (awaiting_marker_name(repo.repo, change.number), AWAITING_MARKER):
            if not any(row.name == name and row.epoch == visit.epoch for row in visit.markers):
                steps.append((name, ""))
        if change.head_revision != repo.commit:
            evidence: dict[str, object] = {
                "repo": repo.repo,
                "submitted": repo.commit,
                "merged_head": change.head_revision,
            }
            if Capability.COMPARE in repo.forge.offered:
                try:
                    comparison = await repo.compare(repo.commit, change.head_revision)
                except (ForgeEscalation, ForgeUnavailable):
                    comparison = None
                if comparison is not None:
                    evidence["compared_commits"] = [c.revision for c in comparison.commits]
            steps.append((f"delivery-findings/merged-head/{repo.repo}", json.dumps(evidence)))
        for name, content in steps:
            try:
                await repo.run.post(name, content)
            except NotRecorded as exc:
                repo.run.say(f"{repo.repo}: {name} was not written (non-fatal): {exc}")

    def _waiting(
        self, repo: RepoLanding, number: int, url: str, marker: StoredArtifact | None
    ) -> AwaitingMerge | NeedsPerson:
        visit = repo.run.visit
        if marker is not None and marker.epoch == visit.epoch and marker.produced_at is not None:
            hours = repo.record.park_timeout_hours or DEFAULT_PARK_TIMEOUT_HOURS
            if visit.now - marker.produced_at >= timedelta(hours=hours):
                return NeedsPerson(
                    ActionEscalation(
                        EscalationCause.PARK_TIMEOUT, f"{repo.repo}#{number} exceeded its {hours} hour review timeout"
                    ),
                    {"number": number, "url": url or "-"},
                )
        return AwaitingMerge(number, url)


def _marked_url(marker: StoredArtifact) -> str:
    """Where the change ``marker`` names is read; empty when its payload does not say."""
    decoded = decode_pr_marker(marker.name, marker.epoch, marker.data)
    return decoded.url if decoded is not None else ""
