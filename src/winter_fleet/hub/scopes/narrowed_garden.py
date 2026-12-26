"""The garden's and the cadences' narrowed reads, which ``NarrowedReads`` (``src/winter_fleet/hub/scopes/narrowed.py``)
holds: a port type each for findings, proposals, routines, scopes, cadences and runs, over adapters confined to the
projects the request may read."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from winter_fleet.foundation.findings import FindingState
from winter_fleet.foundation.garden_proposals import GardenProposalOrigin
from winter_fleet.hub.domain.cadence.kept_by import KeptBy
from winter_fleet.hub.domain.cadence.model import Cadence
from winter_fleet.hub.domain.cadence.ports import IReadCadenceRepository
from winter_fleet.hub.domain.cadence.services import CadenceReading, CadenceView, ErrandView
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.garden.findings.model import Finding, FindingFact, FindingPage, IReadFindingRepository
from winter_fleet.hub.domain.garden.findings.trend import GardenTrendService, Trend, TrendWindow
from winter_fleet.hub.domain.garden.proposals.closure import (
    GardenProposalClosure,
    IReadGardenProposalClosureRepository,
)
from winter_fleet.hub.domain.garden.proposals.model import (
    GardenProposal,
    GardenProposalCounts,
    GardenProposalPage,
    IReadGardenProposalRepository,
)
from winter_fleet.hub.domain.garden.routines import IReadRoutineRepository, IReadRoutineScopeRepository, Routine
from winter_fleet.hub.domain.garden.runs.baselines import RoutineBaseline, RoutineBaselineService
from winter_fleet.hub.domain.garden.runs.history import GardenRunService, RunDelta, RunEscalation, RunSummary
from winter_fleet.hub.domain.garden.runs.sweeps import GardenSweeps, GardenSweepsService, SweepWindow
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, Scope


class NarrowedFindingReads:
    """The findings of the projects a narrowed request may read. ``whole`` is whether those are every project."""

    def __init__(self, findings: IReadFindingRepository, *, whole: bool) -> None:
        self._findings = findings
        self._whole = whole

    def get_with_facts(self, finding_id: str) -> tuple[Finding, list[FindingFact]] | None:
        """A finding and its fact chain, oldest first. A finding may be superseded by one of another project, which a
        fact names only when the request may read it."""
        found = self._findings.get_with_facts(finding_id)
        if found is None or self._whole:
            return found
        finding, facts = found
        absorbers = sorted({fact.superseded_by for fact in facts if fact.superseded_by is not None})
        shown = self._findings.get_many(absorbers)
        return finding, [fact if fact.superseded_by in shown else replace(fact, superseded_by=None) for fact in facts]

    def list_page(
        self,
        *,
        project_id: str | None,
        routine_name: str | None,
        scope_slug: str | None,
        source: str | None,
        class_: str | None,
        state: FindingState | None,
        include_gone: bool,
        descending: bool,
        cursor: str | None,
        limit: int,
    ) -> FindingPage:
        return self._findings.list_page(
            project_id=project_id,
            routine_name=routine_name,
            scope_slug=scope_slug,
            source=source,
            class_=class_,
            state=state,
            include_gone=include_gone,
            descending=descending,
            cursor=cursor,
            limit=limit,
        )

    def distinct_classes(
        self, *, project_id: str | None, routine_name: str | None, scope_slug: str | None
    ) -> list[str]:
        return self._findings.distinct_classes(project_id=project_id, routine_name=routine_name, scope_slug=scope_slug)


class NarrowedProposalReads:
    """The garden proposals of the projects a narrowed request may read, and their closures."""

    def __init__(
        self, proposals: IReadGardenProposalRepository, closures: IReadGardenProposalClosureRepository
    ) -> None:
        self._proposals = proposals
        self._closures = closures

    def get(self, proposal_id: str) -> GardenProposal | None:
        return self._proposals.get(proposal_id)

    def list_page(
        self, *, cursor: str | None, limit: int, origin: GardenProposalOrigin | None, project_id: str | None
    ) -> GardenProposalPage:
        return self._proposals.list_page(cursor=cursor, limit=limit, origin=origin, project_id=project_id)

    def counts_by_class(
        self,
        *,
        since: datetime,
        until: datetime,
        routine_name: str | None,
        project_id: str | None,
        origin: GardenProposalOrigin | None,
    ) -> list[GardenProposalCounts]:
        return self._proposals.counts_by_class(
            since=since, until=until, routine_name=routine_name, project_id=project_id, origin=origin
        )

    def closure_of(self, proposal_id: str) -> GardenProposalClosure | None:
        return self._closures.get(proposal_id)

    def closures_of(self, proposal_ids: Sequence[str]) -> dict[str, GardenProposalClosure]:
        return self._closures.get_many(proposal_ids)


class NarrowedScopeReads:
    """The scopes of the projects a narrowed request may read, and the routines linked to one."""

    def __init__(self, scopes: IReadScopeRepository, links: IReadRoutineScopeRepository) -> None:
        self._scopes = scopes
        self._links = links

    def get(self, project_id: str, slug: str) -> Scope | None:
        return self._scopes.get(project_id, slug)

    def list_all(self, project_id: str | None = None) -> list[Scope]:
        return self._scopes.list_all(project_id)

    def routines_of(self, scope: Scope) -> list[str]:
        return self._links.list_routines(scope.scope_id)


class NarrowedRoutineReads:
    """The routines of the projects a narrowed request may read, and what each one's runs have recorded."""

    def __init__(
        self,
        routines: IReadRoutineRepository,
        links: IReadRoutineScopeRepository,
        *,
        baselines: RoutineBaselineService,
        sweeps: GardenSweepsService,
        trends: GardenTrendService,
    ) -> None:
        self._routines = routines
        self._links = links
        self._baselines = baselines
        self._sweeps = sweeps
        self._trends = trends

    def get(self, routine_id: str) -> Routine | None:
        return self._routines.get(routine_id)

    def get_by_slug(self, project_id: str, slug: str) -> Routine | None:
        return self._routines.get_by_slug(project_id, slug)

    def list_all(self, project_id: str | None = None) -> list[Routine]:
        return self._routines.list_all(project_id)

    def scopes_of(self, routine: Routine) -> list[str]:
        return self._links.list_scopes(routine.routine_id)

    def scopes_of_all(self, routines: Sequence[Routine]) -> dict[str, list[str]]:
        """:meth:`scopes_of`'s batched sibling, by routine id."""
        return self._links.list_scopes_for([routine.routine_id for routine in routines])

    def baselines_for(self, routine: Routine) -> list[RoutineBaseline]:
        """The routine's baselines, each counting the landings of the request's projects alone."""
        return self._baselines.baselines_for(routine)

    def sweeps(self, routine: Routine, window: SweepWindow) -> GardenSweeps:
        return self._sweeps.sweeps(routine, since=window.since, until=window.until)

    def trend(self, routine: Routine, window: TrendWindow) -> Trend:
        return self._trends.trend(routine, window)


class NarrowedCadenceReads:
    """The cadences of the projects a narrowed request may read, their attention and their errands."""

    def __init__(self, cadences: IReadCadenceRepository, reading: CadenceReading) -> None:
        self._cadences = cadences
        self._reading = reading

    def get(self, cadence_id: str) -> Cadence | None:
        return self._cadences.get(cadence_id)

    def list_all(self) -> list[Cadence]:
        return self._cadences.list_all()

    def show(self, cadence_id: str) -> CadenceView | None:
        return self._reading.show(cadence_id)

    def list_cadences(self, project_id: str | None = None, *, include_retired: bool = False) -> list[CadenceView]:
        return self._reading.list_cadences(project_id, include_retired=include_retired)

    def errands(self, cadence: Cadence) -> list[ErrandView]:
        return self._reading.errands(cadence)

    def kept_by(self, routines: Sequence[Routine], *, project_id: str | None) -> dict[str, tuple[KeptBy, ...]]:
        return self._reading.kept_by(routines, project_id=project_id)


class NarrowedRunReads:
    """The routine runs of the projects a narrowed request may read. A takeover command names the run's runner, so a
    caller without the tenant-wide view gets an escalation with both commands empty."""

    def __init__(self, runs: GardenRunService, *, tenant_view: bool) -> None:
        self._runs = runs
        self._tenant_view = tenant_view

    def list_runs(self, *, since: datetime | None, until: datetime | None, project_id: str | None) -> list[RunSummary]:
        runs = self._runs.list_runs(since=since, until=until, project_id=project_id)
        return [replace(run, escalation=self._shown(run.escalation)) for run in runs]

    def run_delta(self, chunk: Chunk) -> RunDelta | None:
        delta = self._runs.run_delta(chunk)
        return None if delta is None else replace(delta, escalation=self._shown(delta.escalation))

    def _shown(self, escalation: RunEscalation | None) -> RunEscalation | None:
        if escalation is None or self._tenant_view:
            return escalation
        return replace(escalation, takeover_command="", wrapped_takeover_command="")
