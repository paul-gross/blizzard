"""``GardenRunService`` (unit tier) — the run list and one run's own delta, composed
over fake `IReadGardenRunRepository`/`IReadChunkRecordRepository`/
`IReadChunkFactsRepository`/`IReadFindingRepository` collaborators. No store: proves the
outcome derivation, the escalation carry, and the artifact-delta fold (added/observed/
gone, positional add-id matching, the observed group's own finding-row lookup) as pure
composition over already-loaded facts."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.hub.api.garden_formats import GardenFormats
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, EscalationFact, MigrationFact, TransitionFact
from winter_fleet.hub.domain.chunk.ports.queue import QueueList
from winter_fleet.hub.domain.chunk.ports.record import ChunkPage, QueueKey
from winter_fleet.hub.domain.garden.findings.model import Finding, FindingFact, FindingPage
from winter_fleet.hub.domain.garden.runs.history import (
    DeliveredSet,
    DeliveredSetRaw,
    GardenRunService,
    RunDeliveries,
    RunIdentity,
)
from winter_fleet.hub.domain.kernel.transactions import ReadTransaction
from winter_fleet.hub.domain.projects.model import ProjectId

_PROJECT = "proj_test"


_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_SINCE = datetime(2025, 12, 1, tzinfo=UTC)
_UNTIL = datetime(2026, 2, 1, tzinfo=UTC)


@dataclass
class _FakeRepo:
    records: list[RunDeliveries] = field(default_factory=list[RunDeliveries])
    identities: dict[str, RunIdentity] = field(default_factory=dict[str, RunIdentity])
    delivered: dict[str, list[DeliveredSetRaw]] = field(default_factory=dict[str, list[DeliveredSetRaw]])

    def runs_in_window(self, *, since: datetime, until: datetime, project_id: str | None = None) -> list[RunDeliveries]:
        return [r for r in self.records if since <= r.identity.minted_at < until]

    def run_identity(self, chunk_id: str) -> RunIdentity | None:
        return self.identities.get(chunk_id)

    def delivered_sets(self, chunk_id: str) -> list[DeliveredSetRaw]:
        return self.delivered.get(chunk_id, [])


@dataclass
class _FakeChunkRecords:
    chunks: dict[str, Chunk] = field(default_factory=dict[str, Chunk])

    def exists(self, chunk_id: str) -> bool:
        return chunk_id in self.chunks

    def get(self, chunk_id: str, *, transaction: object = None) -> Chunk | None:
        return self.chunks.get(chunk_id)

    def get_many(self, chunk_ids: Sequence[str], *, transaction: object = None) -> dict[str, Chunk]:
        return {chunk_id: c for chunk_id in chunk_ids if (c := self.chunks.get(chunk_id)) is not None}

    def graph_id_of_many(self, chunk_ids: Sequence[str]) -> dict[str, str]:
        return {chunk_id: c.graph_id for chunk_id in chunk_ids if (c := self.chunks.get(chunk_id)) is not None}

    def projects_of(self, chunk_ids: Collection[str]) -> dict[str, ProjectId]:
        raise NotImplementedError

    def list_ready(
        self, *, statuses: Mapping[str, ChunkStatus] | None = None, transaction: object = None
    ) -> list[Chunk]:
        return []

    def list_not_ready(
        self, *, statuses: Mapping[str, ChunkStatus] | None = None, transaction: object = None
    ) -> list[Chunk]:
        return []

    def queue_keys(self, list_: QueueList, *, statuses: Mapping[str, ChunkStatus]) -> list[QueueKey]:
        return []

    def list_all(self) -> list[Chunk]:
        return list(self.chunks.values())

    def pinned_to_actionless_hub_nodes(self) -> list[str]:
        return []

    def newest_done(self, *, limit: int, project: ProjectId | None = None) -> list[str]:
        raise NotImplementedError

    def list_page(
        self,
        *,
        cursor: str | None = None,
        limit: int,
        done_since: datetime | None = None,
        done_kept: Collection[str] = (),
        project: ProjectId | None = None,
    ) -> ChunkPage:
        raise NotImplementedError


@dataclass
class _FakeChunkFacts:
    def owns_shell_lease(
        self, chunk_id: str, epoch: int, runner_id: str, lease_id: str, *, transaction: object
    ) -> bool:
        raise NotImplementedError

    facts: dict[str, ChunkFacts] = field(default_factory=dict[str, ChunkFacts])

    def load_facts(self, chunk_id: str, *, transaction: object = None) -> ChunkFacts | None:
        return self.facts.get(chunk_id)

    def facts_of(self, chunk: Chunk, *, transaction: object = None) -> ChunkFacts | None:
        return self.facts.get(chunk.chunk_id)

    def restarted_past(self, chunk_id: str, epoch: int) -> bool:
        return ChunkFacts.or_default(self.facts.get(chunk_id)).restarted_past(epoch)

    def load_all_facts(self) -> dict[str, ChunkFacts]:
        return dict(self.facts)

    def load_facts_for(
        self, chunk_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, ChunkFacts]:
        return {chunk_id: f for chunk_id in chunk_ids if (f := self.facts.get(chunk_id)) is not None}

    def movement_facts_for(self, chunk_ids: Sequence[str]) -> dict[str, ChunkFacts]:
        return self.load_facts_for(chunk_ids)

    def status_facts_for(self, chunk_ids: Sequence[str], *, transaction: object = None) -> dict[str, ChunkFacts]:
        return self.load_facts_for(chunk_ids)

    def load_live_statuses(self, *, transaction: object = None) -> dict[str, ChunkStatus]:
        return {chunk_id: f.status() for chunk_id, f in self.facts.items()}

    def delivering_chunk_ids(self) -> list[str]:
        return sorted(chunk_id for chunk_id, f in self.facts.items() if f.status() is ChunkStatus.DELIVERING)

    def status_counts(self, *, project: ProjectId | None = None) -> dict[ChunkStatus, int]:
        raise NotImplementedError

    def done_since_count(self, since: datetime, *, project: ProjectId | None = None) -> int:
        raise NotImplementedError


@dataclass
class _FakeFindings:
    """`IReadFindingRepository`'s read side, narrowed to the one method the delta read
    calls — `calls` records each batch so a per-id read cannot pass unnoticed."""

    findings: dict[str, Finding] = field(default_factory=dict[str, Finding])
    calls: list[list[str]] = field(default_factory=list[list[str]])

    def get(self, finding_id: str) -> Finding | None:
        raise NotImplementedError

    def get_many(self, finding_ids: Sequence[str]) -> dict[str, Finding]:
        self.calls.append(list(finding_ids))
        return {fid: f for fid in finding_ids if (f := self.findings.get(fid)) is not None}

    def get_with_facts(self, finding_id: str) -> tuple[Finding, list[FindingFact]] | None:
        raise NotImplementedError

    def list_for(
        self, project_id: str, routine_name: str, scope_slug: str, *, include_gone: bool = False
    ) -> list[Finding]:
        raise NotImplementedError

    def list_for_routine(
        self, project_id: str, routine_name: str, *, include_gone: bool = False, exclude_exited: bool = False
    ) -> list[Finding]:
        raise NotImplementedError

    def list_across_routines(
        self, project_id: str, scope_slug: str | None = None, *, include_gone: bool = False
    ) -> list[Finding]:
        raise NotImplementedError

    def list_by_source(
        self,
        project_id: str,
        *,
        scope_slug: str,
        source: str,
        include_gone: bool = False,
        exclude_exited: bool = False,
    ) -> list[Finding]:
        raise NotImplementedError

    def list_page(
        self,
        *,
        project_id: str | None,
        routine_name: str | None,
        scope_slug: str | None,
        source: str | None = None,
        class_: str | None = None,
        state: str | None = None,
        include_gone: bool = False,
        descending: bool = False,
        cursor: str | None = None,
        limit: int,
    ) -> FindingPage:
        raise NotImplementedError

    def distinct_classes(
        self, *, project_id: str | None, routine_name: str | None, scope_slug: str | None
    ) -> list[str]:
        raise NotImplementedError

    def has_delivery_for_proposal(self, proposal_id: str) -> bool:
        raise NotImplementedError


def _finding(finding_id: str, *, class_: str = "stale-docstring", locus: str = "a.py:1", summary: str = "s") -> Finding:
    return Finding(
        project_id=_PROJECT,
        finding_id=finding_id,
        routine_name="nightly",
        scope_slug="blizzard",
        class_=class_,
        locus=locus,
        summary=summary,
        introduced=None,
        introduced_at=None,
        first_observed_at=_T0,
        live=True,
        state="live",
        note=None,
        last_seen_at=_T0,
        observed_count=1,
    )


def _chunk(chunk_id: str, *, graph_id: str = "gr_1") -> Chunk:
    return Chunk(chunk_id=chunk_id, graph_id=graph_id, work_refs=[], minted_at=_T0)


def _identity(
    chunk_id: str, *, routine_name: str = "nightly", scope_slug: str = "blizzard", mode: RunMode = RunMode.FULL
) -> RunIdentity:
    return RunIdentity(chunk_id=chunk_id, routine_name=routine_name, scope_slug=scope_slug, mode=mode, minted_at=_T0)


def _service(
    repo: _FakeRepo | None = None,
    chunk_records: _FakeChunkRecords | None = None,
    chunk_facts: _FakeChunkFacts | None = None,
    findings: _FakeFindings | None = None,
) -> GardenRunService:
    return GardenRunService(
        repo=repo or _FakeRepo(),
        chunk_records=chunk_records or _FakeChunkRecords(),
        chunk_facts=chunk_facts or _FakeChunkFacts(),
        formats=GardenFormats(),
        findings=findings or _FakeFindings(),
        clock=FixedClock(_UNTIL),
    )


def _delta_artifact(findings: list[dict[str, object]], *, measurement: str | None = None) -> str:
    return json.dumps(
        {"scope": "blizzard", "revisions": {"blizzard": "aaa"}, "measurement": measurement, "findings": findings}
    )


# --------------------------------------------------------------------------- #
# list_runs


def test_a_delivered_run_reports_its_outcome_and_finding_sets() -> None:
    identity = _identity("ch_1")
    delivered = [
        DeliveredSet(
            finding_set_id="fins_1",
            revisions={"blizzard": "aaa"},
            measurement="score: 4",
            added_count=4,
            observed_count=52,
            gone_count=1,
        )
    ]
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=delivered)])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert row.chunk_id == "ch_1"
    assert row.routine_name == "nightly"
    assert row.outcome == ChunkStatus.READY
    assert row.escalation is None
    assert row.delivered == delivered


def test_an_escalated_run_carries_its_node_and_takeover_command() -> None:
    identity = _identity("ch_1")
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=[])])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1", graph_id="gr_9")})
    facts = ChunkFacts(
        minted=True,
        promoted=True,
        transitions=[
            TransitionFact(
                to_node_id="nd_build", to_node_executor=Executor.RUNNER, epoch=1, recorded_at=_T0, from_node_id=None
            )
        ],
        escalations=[
            EscalationFact(epoch=1, recorded_at=_T0, takeover_command="resume", wrapped_takeover_command="wrapped")
        ],
    )
    chunk_facts = _FakeChunkFacts(facts={"ch_1": facts})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert row.outcome == ChunkStatus.NEEDS_HUMAN
    assert row.escalation is not None
    assert row.escalation.graph_id == "gr_9"
    assert row.escalation.node_id == "nd_build"
    assert row.escalation.takeover_command == "resume"
    assert row.escalation.wrapped_takeover_command == "wrapped"


def test_an_escalation_reports_the_node_it_opened_on_not_a_later_migration() -> None:
    """A migration never supersedes `ChunkFacts.open_escalation`, so one recorded
    after the escalation can re-pin the chunk elsewhere while it stays open — the row
    must still name the node the escalation was actually raised from."""
    identity = _identity("ch_1")
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=[])])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1", graph_id="gr_new")})
    facts = ChunkFacts(
        minted=True,
        promoted=True,
        transitions=[
            TransitionFact(
                to_node_id="nd_build",
                to_node_executor=Executor.RUNNER,
                epoch=1,
                recorded_at=_T0,
                from_node_id=None,
                graph_id="gr_old",
            )
        ],
        escalations=[
            EscalationFact(epoch=1, recorded_at=_T0, takeover_command="resume", wrapped_takeover_command="wrapped")
        ],
        migrations=[
            MigrationFact(
                from_node_id="nd_build",
                from_graph_id="gr_old",
                to_graph_id="gr_new",
                landed_node_id="nd_entry",
                choice_name=None,
                model=None,
                epoch=2,
                recorded_at=_T0.replace(year=_T0.year + 1),
            )
        ],
    )
    chunk_facts = _FakeChunkFacts(facts={"ch_1": facts})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert row.escalation is not None
    assert row.escalation.graph_id == "gr_old"
    assert row.escalation.node_id == "nd_build"


def test_an_escalation_with_no_movement_before_it_names_the_chunks_graph_and_no_node() -> None:
    identity = _identity("ch_1")
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=[])])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1", graph_id="gr_own")})
    facts = ChunkFacts(
        minted=True,
        promoted=True,
        escalations=[
            EscalationFact(epoch=1, recorded_at=_T0, takeover_command="resume", wrapped_takeover_command="wrapped")
        ],
        migrations=[
            MigrationFact(
                from_node_id="nd_build",
                from_graph_id="gr_old",
                to_graph_id="gr_new",
                landed_node_id="nd_entry",
                choice_name=None,
                model=None,
                epoch=2,
                recorded_at=_T0.replace(year=_T0.year + 1),
            )
        ],
    )
    chunk_facts = _FakeChunkFacts(facts={"ch_1": facts})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert row.outcome == ChunkStatus.NEEDS_HUMAN
    assert row.escalation is not None
    assert (row.escalation.graph_id, row.escalation.node_id) == ("gr_own", None)
    assert (row.escalation.takeover_command, row.escalation.wrapped_takeover_command) == ("resume", "wrapped")


def test_a_run_that_delivered_nothing_still_lists_with_an_empty_delivered_list() -> None:
    """A run that delivered an empty finding list still leaves a `finding_sets` row —
    it is reported, not confused with an escalated run that left none at all."""
    identity = _identity("ch_1")
    delivered = [
        DeliveredSet(
            finding_set_id="fins_empty",
            revisions={},
            measurement=None,
            added_count=0,
            observed_count=0,
            gone_count=0,
        )
    ]
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=delivered)])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert row.delivered == delivered


def test_several_delivered_sets_from_one_run_stay_separate_never_merged() -> None:
    identity = _identity("ch_1")
    delivered = [
        DeliveredSet(
            finding_set_id="fins_1",
            revisions={"a": "1"},
            measurement=None,
            added_count=2,
            observed_count=0,
            gone_count=0,
        ),
        DeliveredSet(
            finding_set_id="fins_2",
            revisions={"b": "2"},
            measurement="score: 9",
            added_count=0,
            observed_count=3,
            gone_count=0,
        ),
    ]
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=delivered)])
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    (row,) = _service(repo, chunk_records, chunk_facts).list_runs(since=_SINCE, until=_UNTIL)

    assert [d.finding_set_id for d in row.delivered] == ["fins_1", "fins_2"]


def test_a_run_whose_chunk_is_ephemeral_is_absent_from_the_list() -> None:
    identity = _identity("ch_gone")
    repo = _FakeRepo(records=[RunDeliveries(identity=identity, delivered=[])])
    service = _service(repo, _FakeChunkRecords(chunks={}), _FakeChunkFacts(facts={}))

    assert service.list_runs(since=_SINCE, until=_UNTIL) == []


# --------------------------------------------------------------------------- #
# run_delta


def test_run_delta_is_none_for_a_chunk_with_no_run_identity() -> None:
    service = _service(_FakeRepo())

    assert service.run_delta(_chunk("ch_ghost")) is None


def test_run_delta_splits_add_observed_and_gone_into_three_groups() -> None:
    artifact = _delta_artifact(
        [
            {"op": "add", "class": "stale-docstring", "locus": "a.py:1", "summary": "s", "introduced": None},
            {"op": "observed", "id": "fin_seen"},
            {"op": "gone", "id": "fin_missing", "note": "not found this pass"},
        ]
    )
    raw = DeliveredSetRaw(
        finding_set_id="fins_1",
        revisions={"blizzard": "aaa"},
        measurement=None,
        artifact_data=artifact,
        add_finding_ids=["fin_new"],
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    findings = _FakeFindings(findings={"fin_seen": _finding("fin_seen")})

    delta = _service(repo, chunk_records, chunk_facts, findings).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    assert [a.finding_id for a in set_delta.added] == ["fin_new"]
    assert set_delta.added[0].class_ == "stale-docstring"
    assert [o.finding_id for o in set_delta.observed] == ["fin_seen"]
    assert [(g.finding_id, g.note) for g in set_delta.gone] == [("fin_missing", "not found this pass")]


def test_an_add_op_with_no_matching_fact_degrades_to_an_unmatched_finding_id() -> None:
    """A set delivered before `finding_facts.finding_set_id` existed carries
    no add ids at all — the add still renders from the artifact, linked to nothing."""
    artifact = _delta_artifact(
        [{"op": "add", "class": "stale-docstring", "locus": "a.py:1", "summary": "s", "introduced": None}]
    )
    raw = DeliveredSetRaw(
        finding_set_id="fins_old", revisions={}, measurement=None, artifact_data=artifact, add_finding_ids=[]
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    delta = _service(repo, chunk_records, chunk_facts).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    assert set_delta.added[0].finding_id is None


def test_add_ids_are_matched_to_add_ops_positionally() -> None:
    artifact = _delta_artifact(
        [
            {"op": "add", "class": "a", "locus": "a.py:1", "summary": "first", "introduced": None},
            {"op": "observed", "id": "fin_untouched"},
            {"op": "add", "class": "b", "locus": "b.py:2", "summary": "second", "introduced": None},
        ]
    )
    raw = DeliveredSetRaw(
        finding_set_id="fins_1",
        revisions={},
        measurement=None,
        artifact_data=artifact,
        add_finding_ids=["fin_first", "fin_second"],
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    delta = _service(repo, chunk_records, chunk_facts).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    assert [a.finding_id for a in set_delta.added] == ["fin_first", "fin_second"]


def test_an_observed_op_carries_its_findings_class_locus_and_summary() -> None:
    """The artifact repeats no descriptive field for a finding it merely re-observes —
    they come from the finding row the observed id names."""
    artifact = _delta_artifact([{"op": "observed", "id": "fin_seen"}])
    raw = DeliveredSetRaw(
        finding_set_id="fins_1", revisions={}, measurement=None, artifact_data=artifact, add_finding_ids=[]
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})
    findings = _FakeFindings(
        findings={"fin_seen": _finding("fin_seen", class_="dead-code", locus="b.py:7", summary="unused helper")}
    )

    delta = _service(repo, chunk_records, chunk_facts, findings).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    (observed,) = set_delta.observed
    assert observed.finding_id == "fin_seen"
    assert observed.class_ == "dead-code"
    assert observed.locus == "b.py:7"
    assert observed.summary == "unused helper"


def test_an_observed_op_with_no_finding_row_keeps_its_id_and_degrades_to_none_fields() -> None:
    """An observed id naming no finding row still renders — by id alone, with the three
    descriptive fields null rather than fabricated, and never dropped from the group."""
    artifact = _delta_artifact([{"op": "observed", "id": "fin_ghost"}, {"op": "observed", "id": "fin_seen"}])
    raw = DeliveredSetRaw(
        finding_set_id="fins_1", revisions={}, measurement=None, artifact_data=artifact, add_finding_ids=[]
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})
    findings = _FakeFindings(findings={"fin_seen": _finding("fin_seen")})

    delta = _service(repo, chunk_records, chunk_facts, findings).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    assert [o.finding_id for o in set_delta.observed] == ["fin_ghost", "fin_seen"]
    ghost = set_delta.observed[0]
    assert (ghost.class_, ghost.locus, ghost.summary) == (None, None, None)


def test_every_observed_id_in_a_run_is_read_in_one_batched_lookup() -> None:
    """One `get_many` for the whole delta read, across every set the run delivered —
    never one read per observed id."""
    first = _delta_artifact([{"op": "observed", "id": "fin_a"}, {"op": "observed", "id": "fin_b"}])
    second = _delta_artifact([{"op": "observed", "id": "fin_c"}])
    raws = [
        DeliveredSetRaw(
            finding_set_id="fins_1", revisions={}, measurement=None, artifact_data=first, add_finding_ids=[]
        ),
        DeliveredSetRaw(
            finding_set_id="fins_2", revisions={}, measurement=None, artifact_data=second, add_finding_ids=[]
        ),
    ]
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": raws})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})
    findings = _FakeFindings(findings={fid: _finding(fid) for fid in ("fin_a", "fin_b", "fin_c")})

    delta = _service(repo, chunk_records, chunk_facts, findings).run_delta(_chunk("ch_1"))

    assert delta is not None
    assert findings.calls == [["fin_a", "fin_b", "fin_c"]]


def test_a_finding_never_named_in_the_artifact_appears_in_no_group() -> None:
    artifact = _delta_artifact([{"op": "observed", "id": "fin_seen"}])
    raw = DeliveredSetRaw(
        finding_set_id="fins_1", revisions={}, measurement=None, artifact_data=artifact, add_finding_ids=[]
    )
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": [raw]})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})
    findings = _FakeFindings(findings={"fin_seen": _finding("fin_seen")})

    delta = _service(repo, chunk_records, chunk_facts, findings).run_delta(_chunk("ch_1"))

    assert delta is not None
    (set_delta,) = delta.sets
    assert set_delta.added == []
    assert [o.finding_id for o in set_delta.observed] == ["fin_seen"]
    assert set_delta.gone == []


def test_run_delta_keeps_several_sets_from_one_run_separately_grouped() -> None:
    first = _delta_artifact([{"op": "add", "class": "a", "locus": "a.py:1", "summary": "s1", "introduced": None}])
    second = _delta_artifact([{"op": "add", "class": "b", "locus": "b.py:2", "summary": "s2", "introduced": None}])
    raws = [
        DeliveredSetRaw(
            finding_set_id="fins_1", revisions={}, measurement=None, artifact_data=first, add_finding_ids=["fin_1"]
        ),
        DeliveredSetRaw(
            finding_set_id="fins_2", revisions={}, measurement=None, artifact_data=second, add_finding_ids=["fin_2"]
        ),
    ]
    repo = _FakeRepo(identities={"ch_1": _identity("ch_1")}, delivered={"ch_1": raws})
    chunk_records = _FakeChunkRecords(chunks={"ch_1": _chunk("ch_1")})
    chunk_facts = _FakeChunkFacts(facts={"ch_1": ChunkFacts(minted=True, promoted=True)})

    delta = _service(repo, chunk_records, chunk_facts).run_delta(_chunk("ch_1"))

    assert delta is not None
    assert [s.finding_set_id for s in delta.sets] == ["fins_1", "fins_2"]
    assert [s.added[0].finding_id for s in delta.sets] == ["fin_1", "fin_2"]
