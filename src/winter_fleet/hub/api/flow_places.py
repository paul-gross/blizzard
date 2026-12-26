"""Rendering flows and the places chunks hold in them as the board and the CLI read them. The places are the domain's
own (:meth:`FlowLine.places_of`); nothing here judges a state."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.flow_outcomes import FlowOutcome
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.roles import collaborator, dto
from winter_fleet.hub.api.chunk_audience import ChunkAudience
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts
from winter_fleet.hub.domain.config.repositories import (
    ConfiguredRepository,
    IReadRepositoryRecordRepository,
    RepositoryId,
)
from winter_fleet.hub.domain.delivery.flows import Flow, FlowFact, FlowLine, FlowOverview, FlowPlace, Submission, Turn
from winter_fleet.hub.domain.delivery.lines import FlowLineFactory
from winter_fleet.hub.domain.delivery.ports.flows import IReadFlows, IReadFlowViews
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.wire.flow import (
    ChunkFlowPlaceView,
    FlowFactView,
    FlowPlaceView,
    FlowTurnView,
    FlowView,
)
from winter_fleet.wire.vocabulary import open_value


def fact_view(fact: FlowFact) -> FlowFactView:
    return FlowFactView(
        id=fact.id,
        flow_id=fact.flow_id,
        submission_id=fact.submission_id,
        chunk_id=fact.chunk_id,
        kind=fact.kind,
        at=iso_utc(fact.at),
        outcome=None if fact.outcome is None else open_value(FlowOutcome, fact.outcome),
        revision=fact.revision,
        verdict=fact.verdict(),
        wait=fact.is_wait(),
        rework=fact.is_rework(),
    )


@collaborator
@dataclass(frozen=True)
class FlowLineRead:
    """One read of a set of submissions' line — the submissions, the open turns among them, the line judged over
    them, and the records of the repositories their flows land on — at one instant. A reader kept to some projects is
    shown their chunks' places alone, numbered from one."""

    line: FlowLine
    turns: Mapping[str, Turn]
    repositories: Mapping[RepositoryId, ConfiguredRepository]
    now: datetime

    def _repository(self, flow: Flow) -> ConfiguredRepository | None:
        return self.repositories.get(RepositoryId(flow.repository_id))

    def chunk_places(self, submissions: Sequence[Submission]) -> dict[str, list[ChunkFlowPlaceView]]:
        """Each of ``submissions``' places on the flows it has yet to land on, by chunk id, in arrival order then each
        submission's ``flows`` order."""
        places: dict[str, list[ChunkFlowPlaceView]] = {}
        for sub in submissions:
            for place in self.line.unlanded_places_of(sub, now=self.now):
                places.setdefault(sub.chunk_id, []).append(self._chunk_place(place))
        return places

    def _chunk_place(self, place: FlowPlace) -> ChunkFlowPlaceView:
        record = self._repository(place.flow)
        return ChunkFlowPlaceView(
            flow_id=place.flow.flow_id,
            resource=place.flow.resource,
            repository_slug=record.slug if record is not None else None,
            repository_name=record.name if record is not None else None,
            branch=place.flow.branch,
            state=place.state,
            in_line=place.in_line,
            position=place.position,
            next_poll_at=iso_utc(place.due_at) if place.due_at is not None else None,
        )

    def in_line(self, flow_id: str) -> bool:
        return any(flow.flow_id == flow_id for sub in self.line.shown_submissions() for flow in sub.flows)

    def flow_view(self, overview: FlowOverview) -> FlowView:
        """``overview``'s flow with its open turn and its line in arrival order."""
        flow = overview.flow
        record = self._repository(flow)
        holding = [sub for sub in self.line.shown_submissions() if any(f.flow_id == flow.flow_id for f in sub.flows)]
        numbered = self.line.shown is not None
        turning = next(
            (
                FlowTurnView(chunk_id=sub.chunk_id, started_at=iso_utc(turn.started_at))
                for sub in holding
                if (turn := self.turns.get(sub.submission_id)) is not None
            ),
            None,
        )
        line = [
            FlowPlaceView(
                chunk_id=place.submission.chunk_id,
                submission_id=place.submission.submission_id,
                arrival=nth if numbered else place.submission.arrival,
                state=place.state,
                in_line=place.in_line,
                position=place.position,
                next_poll_at=iso_utc(place.due_at) if place.due_at is not None else None,
            )
            for nth, sub in enumerate(holding, start=1)
            for place in self.line.places_of(sub, now=self.now)
            if place.flow.flow_id == flow.flow_id
        ]
        return FlowView(
            flow_id=flow.flow_id,
            resource=flow.resource,
            repository_id=flow.repository_id,
            repository_slug=record.slug if record is not None else None,
            repository_name=record.name if record is not None else None,
            branch=flow.branch,
            turn=turning,
            line=line,
            last_verdict=fact_view(overview.last_verdict) if overview.last_verdict is not None else None,
            last_landing=fact_view(overview.last_landing) if overview.last_landing is not None else None,
        )


@dto
@dataclass(frozen=True)
class LineKnown:
    """What a flow line's reader already holds: chunks with their facts, and repository records, by id."""

    chunks: Mapping[str, tuple[Chunk, ChunkFacts]] = field(default_factory=lambda: {})
    repositories: Mapping[RepositoryId, ConfiguredRepository] = field(default_factory=lambda: {})


class FlowLineReads:
    """Reads flow lines — the open submissions and turns, the line builder, the records of the repositories its flows
    land on, and the clock its places are judged at. The submissions and the line are the tenant's, whoever the
    ``audience``; what they do not see is kept from the answer."""

    def __init__(
        self,
        flows: IReadFlows,
        flow_views: IReadFlowViews,
        lines: FlowLineFactory,
        repositories: IReadRepositoryRecordRepository,
        clock: IClock,
        audience: ChunkAudience,
    ) -> None:
        self._flows = flows
        self._flow_views = flow_views
        self._lines = lines
        self._repositories = repositories
        self._clock = clock
        self._audience = audience

    def read(
        self,
        submissions: Sequence[Submission],
        *,
        transaction: ReadTransaction | None = None,
        known: LineKnown | None = None,
    ) -> FlowLineRead:
        """The line over ``submissions``, which must hold every open submission on each flow any of them holds — a
        place depends on every submission ahead of it there, on whatever page that submission's chunk sits.
        ``known`` holds what the caller already read, so only the rest is read; every read joins ``transaction``
        when one is given."""
        known = known or LineKnown()
        turns = {
            turn.submission_id: turn
            for turn in self._flows.open_turns_of([sub.submission_id for sub in submissions], transaction=transaction)
        }
        repository_ids = sorted({RepositoryId(flow.repository_id) for sub in submissions for flow in sub.flows})
        missing = [repository_id for repository_id in repository_ids if repository_id not in known.repositories]
        read = self._repositories.get_many(missing, transaction=transaction) if missing else {}
        line = self._lines.line(submissions, turning=frozenset(turns), transaction=transaction, known=known.chunks)
        return FlowLineRead(
            line=replace(line, shown=self._audience.shown({s.chunk_id for s in submissions}, transaction=transaction)),
            turns=turns,
            repositories={
                repository_id: record
                for repository_id in repository_ids
                if (record := read.get(repository_id) or known.repositories.get(repository_id)) is not None
            },
            now=self._clock.now(),
        )

    def on(self, flow_ids: Sequence[str]) -> FlowLineRead:
        """The line of every open submission on ``flow_ids``, which are every flow of the tenant with one — or those a
        reader kept to some projects sees, whose submissions may also hold a flow not among them."""
        if self._audience.confined is not None:
            return self.around(flow_ids)
        return self.read(self._flow_views.open_submissions_on(flow_ids))

    def around(self, flow_ids: Sequence[str]) -> FlowLineRead:
        """The line of every open submission on ``flow_ids``, and on every other flow one of those holds — whether
        a submission is next turns on each flow it holds."""
        held = self._flow_views.open_submissions_on(flow_ids) if flow_ids else []
        wider = sorted({flow.flow_id for sub in held for flow in sub.flows} - set(flow_ids))
        return self.read(self._flow_views.open_submissions_on([*flow_ids, *wider]) if wider else held)

    def chunk_places(
        self,
        chunk_ids: Sequence[str],
        *,
        transaction: ReadTransaction | None = None,
        known: LineKnown | None = None,
    ) -> dict[str, list[ChunkFlowPlaceView]]:
        """Each named chunk's places, by chunk id; a chunk with no open submission holding a flow has no entry.

        A place depends on the submissions ahead of it, whose chunks may sit on no page that names them, so the line
        is read whole over the flows the chunks hold — a fixed number of batched reads bounded by the line."""
        # Only the named chunks' own submissions read the flows they landed on or resolved as needing no code.
        own = (
            self._flow_views.open_submissions_of(chunk_ids, transaction=transaction, finished=True) if chunk_ids else []
        )
        flow_ids = sorted({flow.flow_id for sub in own for flow in sub.flows})
        if not flow_ids:
            return {}
        read = self.read(
            self._flow_views.open_submissions_on(flow_ids, transaction=transaction),
            transaction=transaction,
            known=known,
        )
        finished = {sub.submission_id: sub for sub in own}
        return read.chunk_places(
            [finished[sub.submission_id] for sub in read.line.submissions if sub.submission_id in finished]
        )
