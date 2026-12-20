"""The transcript lane's per-tick pump — advances each live segment's
forward-read cursor through ``IHarnessTranscriptSource.turns_since`` and enqueues its
record(s) atomically with the cursor write, one-or-more of turn-range
``TranscriptSegmentRecord`` slices — a batch over the per-record cap SPLITS into several
records rather than shrinking/emptying down to one. ``run()`` no-ops while
``ctx.config.transcripts_ship`` is ``False``. Wired into ``tick`` by :class:`TranscriptDrain`."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.runner.environments.repository import (
    EnvBinding,
    IReadEnvironmentRepository,
)
from winter_fleet.runner.environments.workspaces import IWorkspaceSpawnRoots
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import UnavailableHarnessError, UnknownHarnessError
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.harness.transcript import (
    IHarnessTranscriptSource,
    LateToolOutput,
    NormalizedTurn,
    SidechainConversation,
    ToolCall,
    TranscriptBatch,
    TranscriptPosition,
)
from winter_fleet.runner.hub.outbound import OutboundContext, OutboundFacts, OutboundStores
from winter_fleet.runner.leases.liveness import IReadLeaseLivenessRepository, SpawnSettings
from winter_fleet.runner.transcripts.caps import CHUNK_TRANSCRIPT_MAX_BYTES, TRANSCRIPT_RECORD_MAX_BYTES
from winter_fleet.runner.transcripts.ledger import (
    IWriteTranscriptLedgerRepository,
    TranscriptSegmentState,
    TruncationReason,
)
from winter_fleet.runner.transcripts.shipping import PumpOutcome, after_window, plan_window, pre_read

_log = get_logger("winter_fleet.runner.loop")

_EVENT_TRANSCRIPT_SIDECHAIN_DROPPED: EventLogKind = "transcript-sidechain-dropped"


@domain_model
@dataclass(frozen=True)
class ResolvedBindings:
    """One call's held and newest environment bindings, keyed by chunk."""

    held: dict[str, list[EnvBinding]]
    newest: dict[str, EnvBinding]


class TranscriptPumpStores(OutboundStores, Protocol):
    @property
    def environments(self) -> IReadEnvironmentRepository: ...
    @property
    def transcript_ledger(self) -> IWriteTranscriptLedgerRepository: ...
    @property
    def liveness(self) -> IReadLeaseLivenessRepository: ...


class TranscriptPumpConfig(Protocol):
    @property
    def transcripts_ship(self) -> bool: ...
    @property
    def transcript_record_max_bytes(self) -> int | None: ...
    @property
    def transcript_chunk_max_bytes(self) -> int | None: ...


class TranscriptPumpContext(OutboundContext, Protocol):
    @property
    def stores(self) -> TranscriptPumpStores: ...
    @property
    def config(self) -> TranscriptPumpConfig: ...
    @property
    def transcripts_wired(self) -> bool: ...
    @property
    def workspaces(self) -> IWorkspaceSpawnRoots: ...
    def transcript_source_for(self, session: SessionReference) -> IHarnessTranscriptSource: ...
    def invocation_transcript_source_at_root(
        self, session: SessionReference, lease_id: str, generation: int, root: str | None
    ) -> IHarnessTranscriptSource: ...


def resolve_record_max_bytes(ctx: TranscriptPumpContext) -> int:
    """The configured per-record cap, or the module default — shared by
    every producer and consumer of a rendered record's byte size."""
    configured = ctx.config.transcript_record_max_bytes
    return TRANSCRIPT_RECORD_MAX_BYTES if configured is None else configured


#: Backpressure cap on total unacked bytes across the WHOLE outbound buffer, distinct
#: from `CHUNK_TRANSCRIPT_MAX_BYTES`'s per-chunk shipped total — self-clears as the drain catches up.
MAX_BUFFERED_BYTES = 256 * 1024 * 1024

#: Bounds :meth:`TranscriptPump.pump_lease`'s pre-closure read — matches `TranscriptDrain`'s own.
PUMP_LEASE_MAX_SECONDS = 5.0

#: Safety valve on :meth:`TranscriptPump.drain_segment` — bounds a source that never
#: reports ``complete=True`` from looping forever if ``deadline`` is ever ``None``.
_PUMP_LEASE_MAX_ITERATIONS = 1000

#: The sidechain link route this pump resolves: the agent-id join, made
#: across a window boundary out of the segment's own persisted map rather than in-window.
LATE_AGENT_ID_LINK = "agent-id-late"


@domain_model
@dataclass
class _OutstandingBudget:
    """run()'s own local mirror of the buffer's outstanding-bytes total — read from the
    store once, then advanced locally by each segment this run ships, so later segments in
    the same run see the current total without re-reading it."""

    bytes: int

    def accept(self, n: int) -> None:
        self.bytes += n


@domain_model
@dataclass
class _ShippedBytesMirror:
    """This run's own local mirror of each chunk's ``shipped_bytes`` total — seeded from
    one plural read, then advanced locally by each segment this run ships. Never
    cross-tick: each call seeds its own (``blizzard-context:/architecture/crash-correctness/transcripts.md``
    §The pump read)."""

    totals: dict[str, int]

    def before(self, chunk_id: str) -> int:
        return self.totals.get(chunk_id, 0)

    def accept(self, chunk_id: str, n: int) -> None:
        self.totals[chunk_id] = self.before(chunk_id) + n


@dataclass(frozen=True)
class TranscriptPump:
    """Advances every live segment one tick's worth forward — the lane's only producer
    of transcript records."""

    ctx: TranscriptPumpContext

    @property
    def record_max_bytes(self) -> int:
        return resolve_record_max_bytes(self.ctx)

    @property
    def chunk_max_bytes(self) -> int:  # ast-grep-ignore: bzh:property-delegates
        """The configured per-chunk budget, or the module default. Widened for a
        backfill window: a re-ship spends this budget a second time over the same chunk."""
        configured = self.ctx.config.transcript_chunk_max_bytes
        return CHUNK_TRANSCRIPT_MAX_BYTES if configured is None else configured

    def run(self, *, deadline: datetime | None = None) -> None:
        """Pump every open segment. ``deadline`` bounds only how many additional segments a
        run attempts once one is already in flight — never the duration of the one being
        read."""
        if not self.ctx.config.transcripts_ship or not self.ctx.transcripts_wired:
            return
        # Unpaged: the open segments are a live set, never history — an open lease's generations (closure finalizes
        # them) and those a backfill or reship left open on a closed lease, which its rerun resumes and finalizes.
        segments = self.ctx.stores.transcript_ledger.open_transcript_segments()
        # One store read each for the whole run — each segment this run
        # ships advances `budget`/`shipped` locally, so a later segment sees the current
        # totals without re-querying a store this same run's own writes would make stale.
        budget = _OutstandingBudget(self.ctx.stores.transcript_ledger.outstanding_transcript_buffer_bytes())
        shipped = self._shipped_bytes_mirror(segments)
        bindings_by_chunk = self.bindings_for_chunks({segment.chunk_id for segment in segments})
        settings = self.spawn_settings_for(segments)
        for segment in segments:
            if deadline is not None and self.ctx.clock.now() >= deadline:
                break  # this run's bound reached — the rest catch up on a later tick
            self._pump_one_safe(
                segment, budget=budget, shipped=shipped, bindings_by_chunk=bindings_by_chunk, settings=settings
            )

    def pump_lease(self, lease_id: str, *, deadline: datetime | None = None, mark_incomplete: bool = True) -> bool:
        """Drain a closing lease's own still-open segment(s) before finalization excludes
        them from every later ``run()``. Unlike ``run()``, this DRAINS each segment — one
        ``_pump_one`` call only advances one read window, and no later tick is coming — so
        each is pumped until caught up or ``deadline``. A segment never even attempted
        before ``deadline`` is marked truncated too, same as a partially-drained one.
        Returns whether every segment was drained; incomplete segments are marked when requested."""
        if not self.ctx.config.transcripts_ship or not self.ctx.transcripts_wired:
            return True
        segments = self.ctx.stores.transcript_ledger.open_transcript_segments_for_lease(lease_id)
        budget = _OutstandingBudget(self.ctx.stores.transcript_ledger.outstanding_transcript_buffer_bytes())
        shipped = self._shipped_bytes_mirror(segments)
        bindings_by_chunk = self.bindings_for_chunks({segment.chunk_id for segment in segments})
        settings = self.spawn_settings_for(segments)
        complete = True
        for i, segment in enumerate(segments):
            if deadline is not None and self.ctx.clock.now() >= deadline:
                # Every remaining segment loses just as silently as a partially-drained one.
                if mark_incomplete:
                    for remaining in segments[i:]:
                        self._mark_record_truncated(remaining, TruncationReason.LEASE_CLOSURE_INCOMPLETE)
                return False
            drained = self.drain_segment(
                segment.segment_id,
                deadline=deadline,
                incomplete_reason=TruncationReason.LEASE_CLOSURE_INCOMPLETE if mark_incomplete else None,
                budget=budget,
                shipped=shipped,
                bindings_by_chunk=bindings_by_chunk,
                settings=settings,
            )
            complete = drained and complete
        return complete

    def drain_segment(
        self,
        segment_id: str,
        *,
        deadline: datetime | None,
        incomplete_reason: TruncationReason | None = TruncationReason.LEASE_CLOSURE_INCOMPLETE,
        budget: _OutstandingBudget | None = None,
        shipped: _ShippedBytesMirror | None = None,
        bindings_by_chunk: ResolvedBindings | None = None,
        settings: Mapping[tuple[str, int], SpawnSettings] | None = None,
    ) -> bool:
        """Read one segment forward until it is caught up, ``deadline`` passes, or reading
        again would gain nothing — marking ``incomplete_reason`` in the latter two cases.
        ``True`` iff the source was read to its end: a caller that closes the segment out
        must not do so on ``False``, or content it never read is sealed away. A finalized
        segment takes no content: ``False`` without a read."""
        if budget is None:
            budget = _OutstandingBudget(self.ctx.stores.transcript_ledger.outstanding_transcript_buffer_bytes())
        if shipped is None or bindings_by_chunk is None or settings is None:
            segment = self.ctx.stores.transcript_ledger.transcript_segment(segment_id)
            if segment is None:
                return False  # nothing to seed against — the caller's next read finds the same
            if shipped is None:
                shipped = self._shipped_bytes_mirror([segment])
            if bindings_by_chunk is None:
                bindings_by_chunk = self.bindings_for_chunks({segment.chunk_id})
            if settings is None:
                settings = self.spawn_settings_for([segment])
        for _ in range(_PUMP_LEASE_MAX_ITERATIONS):
            segment = self.ctx.stores.transcript_ledger.transcript_segment(segment_id)
            if segment is None:
                return False  # the segment vanished from under us — nothing left to drain
            if not segment.accepts_content:
                return False
            outcome = self._pump_one_safe(
                segment, budget=budget, shipped=shipped, bindings_by_chunk=bindings_by_chunk, settings=settings
            )
            deadline_passed = outcome == "incomplete" and deadline is not None and self.ctx.clock.now() >= deadline
            match after_window(outcome, deadline_passed=deadline_passed):
                case "read_to_end":
                    return True
                case "incomplete":
                    if incomplete_reason is not None:
                        self._mark_record_truncated(segment, incomplete_reason)
                    return False
                case "continue":
                    pass
        # The safety valve: a source that never reports `complete=True` across this many
        # reads is misbehaving — stop and mark, rather than spin forever.
        segment = self.ctx.stores.transcript_ledger.transcript_segment(segment_id)
        if segment is not None and incomplete_reason is not None:
            self._mark_record_truncated(segment, incomplete_reason)
        return False

    def _shipped_bytes_mirror(self, segments: list[TranscriptSegmentState]) -> _ShippedBytesMirror:
        """Seed a fresh per-run mirror over exactly the chunks ``segments`` touch — never
        cross-tick, never cross-call: each ``run()``/``pump_lease()``/``drain_segment`` seeds
        its own, so ``crash-correctness/transcripts.md``'s "re-derived fresh every tick"
        claim about the chunk budget stays true."""
        chunk_ids = sorted({segment.chunk_id for segment in segments})
        totals = self.ctx.stores.transcript_ledger.chunk_transcript_shipped_bytes(chunk_ids)
        return _ShippedBytesMirror(totals)

    def bindings_for_chunks(self, chunks: set[str], *, all_newest: bool = False) -> ResolvedBindings:
        """The bindings this call's segments could need, read once for their chunk set: the held
        ones, plus the newest of each chunk holding none (or every chunk with ``all_newest``).
        Skipped entirely with no chunks."""
        chunk_ids = sorted(chunks)
        if not chunk_ids:
            return ResolvedBindings({}, {})
        environments = self.ctx.stores.environments
        held = environments.held_bindings_for(chunk_ids)
        newest = environments.newest_bindings_for([c for c in chunk_ids if all_newest or not held.get(c)])
        return ResolvedBindings(held, newest)

    def spawn_settings_for(
        self, segments: list[TranscriptSegmentState]
    ) -> Mapping[tuple[str, int], SpawnSettings] | None:
        """The recorded spawn settings of every invocation ``segments`` read, in one read for the whole call; skipped
        with no segments. ``None`` when that read fails: each segment then reads its own inside its per-segment
        isolation, so the failure is caught and marked per segment rather than escaping the entry point."""
        keys = sorted({(segment.lease_id, segment.generation) for segment in segments})
        if not keys:
            return {}
        try:
            return self.ctx.stores.liveness.spawn_settings_for(keys)
        except Exception:
            _log.exception(
                "transcript pump: spawn settings read failed — each segment reads its own", segments=len(keys)
            )
            return None

    def _pump_one_safe(
        self,
        segment: TranscriptSegmentState,
        *,
        budget: _OutstandingBudget,
        shipped: _ShippedBytesMirror,
        bindings_by_chunk: ResolvedBindings,
        settings: Mapping[tuple[str, int], SpawnSettings] | None,
    ) -> PumpOutcome:
        """One segment's own failure must not abort the loop. Returns
        ``"not_attempted"`` on a caught exception — a raising segment must
        not spin ``pump_lease``'s drain loop, but at lease closure it must not read as
        caught-up either, or whatever the source held finalizes with no truncation trace."""
        try:
            return self._pump_one(
                segment, budget=budget, shipped=shipped, bindings_by_chunk=bindings_by_chunk, settings=settings
            )
        except Exception:
            _log.exception(
                "transcript pump: failed to pump segment — continuing with the rest",
                segment_id=segment.segment_id,
                session_id=segment.session_id,
            )
            return "not_attempted"

    def _pump_one(
        self,
        segment: TranscriptSegmentState,
        *,
        budget: _OutstandingBudget,
        shipped: _ShippedBytesMirror,
        bindings_by_chunk: ResolvedBindings,
        settings: Mapping[tuple[str, int], SpawnSettings] | None,
    ) -> PumpOutcome:
        """Advance ``segment`` one read window forward and return its ``PumpOutcome``.
        :func:`~winter_fleet.runner.transcripts.shipping.pre_read` and ``plan_window`` decide; this carries it out."""
        chunk_max_bytes = self.chunk_max_bytes
        budget_before = shipped.before(segment.chunk_id)
        gate = pre_read(
            segment,
            chunk_shipped_bytes=budget_before,
            chunk_max_bytes=chunk_max_bytes,
            outstanding_bytes=budget.bytes,
            max_buffered_bytes=MAX_BUFFERED_BYTES,
        )
        if gate.action == "stop":
            assert gate.stop_reason is not None
            self._stop_shipping(segment, gate.stop_reason)
        if gate.action != "read":
            assert gate.outcome is not None
            return gate.outcome

        spawn_cwd = segment.spawn_cwd
        if spawn_cwd is None:
            # A segment opened before the cwd was frozen: derive it. One outliving its lease's
            # release still reads in the workspace its newest binding named.
            held = bindings_by_chunk.held.get(segment.chunk_id, [])
            binding = held[0] if held else bindings_by_chunk.newest.get(segment.chunk_id)
            spawn_cwd = SpawnCwd(
                self.ctx.workspaces.spawn_root(binding.workspace_id if binding else None),
                binding.workdir if binding else None,
            ).path
        try:
            stamp = (
                settings.get((segment.lease_id, segment.generation))
                if settings is not None
                else self.ctx.stores.liveness.spawn_settings(segment.lease_id, segment.generation)
            )
            source = self.ctx.invocation_transcript_source_at_root(
                segment.session, segment.lease_id, segment.generation, stamp.transcripts_root if stamp else None
            )
        except (UnknownHarnessError, UnavailableHarnessError) as exc:
            # The segment's recorded owner, not this pump's own bug — a read-only side lane
            # that skips this segment for this tick; the lease's own dispatch path escalates it.
            _log.error(
                "transcript pump: segment owner unresolvable — skipping this segment",
                segment_id=segment.segment_id,
                lease_id=segment.lease_id,
                session_id=segment.session_id,
                harness_id=segment.harness_id,
                reason="unavailable" if isinstance(exc, UnavailableHarnessError) else "unknown",
                detail=str(exc),
            )
            return "not_attempted"
        since = TranscriptPosition(segment.cursor) if segment.cursor is not None else None
        batch = source.turns_since(segment.session_id, spawn_cwd=spawn_cwd, since=since)
        if not batch.available:
            return "not_attempted"  # source unavailable this tick — retry from the same cursor next time
        if batch.truncated or batch.sidechain_truncated:
            self._mark_record_truncated(segment, TruncationReason.SOURCE_READ_TRUNCATED)
        new_cursor = batch.next_position.token if batch.next_position is not None else segment.cursor
        # This segment's whole accumulated map, plus whatever this window just named — the
        # link the LATE branches below resolve against.
        parents = {**segment.agent_tool_use_ids, **batch.agent_tool_use_ids}
        # Only a sidechain with no resolvable parent is still dropped. The latch is taken where
        # the warning is emitted, so a raise before it cannot latch an unwarned agent.
        dropped_sidechains = [sc.agent_id for sc in batch.unlinked_sidechains if _parent_of(sc, parents) is None]

        has_content = bool(batch.turns or batch.late_tool_outputs or _linkable(batch, parents))
        if not has_content:
            plan = plan_window(
                cursor=segment.cursor,
                new_cursor=new_cursor,
                has_content=False,
                total_bytes=0,
                chunk_shipped_bytes=budget_before,
                chunk_max_bytes=chunk_max_bytes,
                complete=batch.complete,
            )
            if plan.action == "advance_cursor":
                assert new_cursor is not None
                self.ctx.stores.transcript_ledger.advance_transcript_cursor(
                    segment.segment_id,
                    cursor=new_cursor,
                    normalizer_version=batch.normalizer_version,
                    harness_version=batch.harness_version,
                    agent_tool_use_ids=batch.agent_tool_use_ids,
                )
            if dropped_sidechains:
                self._warn_sidechains_dropped(segment, dropped_sidechains)
            return plan.outcome

        # Content present, so the cursor must advance past it or the same turns re-ship every
        # tick. Planned before any record is built: a stuck window builds nothing.
        stuck = plan_window(
            cursor=segment.cursor,
            new_cursor=new_cursor,
            has_content=True,
            total_bytes=0,
            chunk_shipped_bytes=0,
            chunk_max_bytes=chunk_max_bytes,
            complete=batch.complete,
        )
        if stuck.action == "stuck":
            _log.error(
                "transcript pump: turns present but cursor did not advance — skipping segment this tick",
                segment_id=segment.segment_id,
                session_id=segment.session_id,
            )
            # A dropped sidechain observed on a stuck-cursor tick must still warn, or the
            # latch below means it never warns at all.
            if dropped_sidechains:
                self._warn_sidechains_dropped(segment, dropped_sidechains)
            # Genuine loss, not caught-up — `"caught_up"` here would finalize the
            # segment at lease closure with no truncation trace (see `_pump_one`'s own docstring).
            return stuck.outcome
        assert new_cursor is not None

        turn_range_start = segment.shipped_turns
        built = _build_records(
            segment, batch, turn_range_start, record_max_bytes=self.record_max_bytes, parents=parents
        )
        records, any_shrunk, any_unshippable = built.records, built.any_shrunk, built.any_unshippable
        # The source's own tail-cap signal rides the LAST record this batch produced.
        if batch.truncated or batch.sidechain_truncated:
            records[-1]["record_truncated"] = True
        payloads = [json.dumps(record) for record in records]
        total_bytes = sum(len(p.encode("utf-8")) for p in payloads)

        plan = plan_window(
            cursor=segment.cursor,
            new_cursor=new_cursor,
            has_content=True,
            total_bytes=total_bytes,
            chunk_shipped_bytes=budget_before,
            chunk_max_bytes=chunk_max_bytes,
            complete=batch.complete,
        )
        if plan.action == "stop":
            # All-or-nothing: every record here advances the SAME cursor write, so
            # shipping only some would silently lose the rest's turns forever.
            assert plan.stop_reason is not None
            self._stop_shipping(segment, plan.stop_reason)
            if dropped_sidechains:  # this branch already read a real batch
                self._warn_sidechains_dropped(segment, dropped_sidechains)
            return plan.outcome

        self.ctx.stores.transcript_ledger.record_transcript_deltas(
            segment_id=segment.segment_id,
            chunk_id=segment.chunk_id,
            cursor=new_cursor,
            shipped_bytes=segment.shipped_bytes + total_bytes,
            # The SYNTHESIZED turns count too, or the next window's `turn_range_start`
            # overlaps them and the hub's natural key rejects the re-used range.
            shipped_turns=segment.shipped_turns + built.turn_count,
            normalizer_version=batch.normalizer_version,
            harness_version=batch.harness_version,
            payloads=payloads,
            created_at=self.ctx.clock.now(),
            agent_tool_use_ids=batch.agent_tool_use_ids,
        )
        budget.accept(total_bytes)
        shipped.accept(segment.chunk_id, total_bytes)
        # Order here does not matter: the store keeps the worse of the two
        # by the explicit severity each call carries, not by which call happened last.
        if any_shrunk:
            self._mark_record_truncated(segment, TruncationReason.RECORD_CAP_EXCEEDED)
        if any_unshippable:
            self._mark_record_truncated(segment, TruncationReason.RECORD_UNSHIPPABLE)
        if dropped_sidechains:
            self._warn_sidechains_dropped(segment, dropped_sidechains)
        return plan.outcome

    def _stop_shipping(self, segment: TranscriptSegmentState, reason: str) -> None:
        changed = self.ctx.stores.transcript_ledger.stop_transcript_segment_shipping(segment.segment_id, reason=reason)
        if changed:
            self._warn(segment, reason)

    def _mark_record_truncated(self, segment: TranscriptSegmentState, reason: TruncationReason) -> None:
        # Latched per (segment, reason) by the store — see its own docstring.
        changed = self.ctx.stores.transcript_ledger.mark_transcript_record_truncated(
            segment.segment_id, reason=reason, severity=reason.severity
        )
        if changed:
            self._warn(segment, reason)

    def _warn(self, segment: TranscriptSegmentState, reason: str) -> None:
        OutboundFacts(self.ctx).transcript_truncated(
            chunk_id=segment.chunk_id, segment_id=segment.segment_id, reason=reason, at=self.ctx.clock.now()
        )

    def _warn_sidechains_dropped(self, segment: TranscriptSegmentState, agent_ids: list[str | None]) -> None:
        # Latched per (segment, agent_id) via the store — fires only the first time this
        # segment warns about a given agent, never once per tick it recurs.
        newly = [
            agent_id
            for agent_id in agent_ids
            if self.ctx.stores.transcript_ledger.mark_sidechain_dropped_warned(segment.segment_id, agent_id=agent_id)
        ]
        if not newly:
            return
        agent_ids = newly
        OutboundFacts(self.ctx).event(
            kind=_EVENT_TRANSCRIPT_SIDECHAIN_DROPPED,
            chunk_id=segment.chunk_id,
            lease_id=None,
            node_name=None,
            message=(
                f"transcript segment {segment.segment_id} newly observed "
                f"{len(agent_ids)} unlinked sidechain(s) (latched, not re-warned)"
            ),
            detail={"segment_id": segment.segment_id, "agent_ids": agent_ids},
            at=self.ctx.clock.now(),
        )


def turn_wire(turn: NormalizedTurn, index: int) -> dict[str, Any]:
    return {
        "index": index,
        "kind": turn.kind,
        "timestamp": iso_utc(turn.timestamp) if turn.timestamp is not None else None,
        "text": turn.text,
        "tool": tool_wire(turn.tool) if turn.tool is not None else None,
        "thinking_redacted": turn.thinking_redacted,
        "sidechain": sidechain_wire(turn.sidechain) if turn.sidechain is not None else None,
        "truncated": turn.truncated,
    }


def tool_wire(tool: ToolCall) -> dict[str, Any]:
    return {
        "name": tool.name,
        # Deep, not shallow — the shrink pass recurses into and mutates NESTED
        # containers too (e.g. `MultiEdit.edits`), which a shallow copy still shares.
        "input": copy.deepcopy(tool.input),
        "input_unparsed": tool.input_unparsed,
        "input_shape": tool.input_shape,
        "tool_use_id": tool.tool_use_id,
        "output": tool.output,
        "output_truncated": tool.output_truncated,
        # Not a harness-seam field: only the shrink pass, mutating this dict, ever sets it True.
        "input_truncated": False,
        # Only `_output_patch_wire` sets this True; written explicit here so the stored payload
        # already carries every wire-model default `TranscriptDrain.estimated_size` sizes from.
        "output_patch": False,
    }


def _late_link_wires(batch: TranscriptBatch, start_index: int, parents: Mapping[str, str]) -> list[dict[str, Any]]:
    """The turns this window synthesizes for content whose own anchor shipped in an earlier
    one: an output for a call already on the hub, and a subagent conversation
    whose spawning turn likewise. Both name that anchor by ``tool_use_id``, the only handle
    that survives a window boundary — and `lease_content_view`'s own index renumbering."""
    wires: list[dict[str, Any]] = []
    for late in batch.late_tool_outputs:
        wires.append(_output_patch_wire(late, start_index + len(wires)))
    for sidechain in batch.unlinked_sidechains:
        parent = _parent_of(sidechain, parents)
        if parent is None:
            continue  # genuinely unlinkable — the caller warns, and it stays dropped
        wires.append(_late_sidechain_wire(sidechain, start_index + len(wires), parent))
    return wires


def _output_patch_wire(late: LateToolOutput, index: int) -> dict[str, Any]:
    """A `tool` turn carrying only an output, for the call named by ``tool_use_id``, marked
    ``output_patch`` so it never reads as a second call."""
    return {
        "index": index,
        "kind": "tool",
        "timestamp": None,
        "text": "",
        "tool": {
            "name": "",
            "input": {},
            "input_unparsed": None,
            "input_shape": "absent",
            "tool_use_id": late.tool_use_id,
            "output": late.output,
            "output_truncated": late.output_truncated,
            "input_truncated": False,
            "output_patch": True,
        },
        "thinking_redacted": False,
        "sidechain": None,
        "truncated": False,
    }


def _late_sidechain_wire(sidechain: SidechainConversation, index: int, parent_tool_use_id: str) -> dict[str, Any]:
    """A top-level `sidechain` turn for a conversation whose spawning turn already shipped —
    the wire's own shape for one carried apart from its parent, now naming that parent."""
    return {
        "index": index,
        "kind": "sidechain",
        "timestamp": None,
        "text": "",
        "tool": None,
        "thinking_redacted": False,
        # `link` names the route that ATTACHED it, and this one did attach — leaving
        # "unlinked" here would label a linked conversation as orphaned on every board.
        "sidechain": {
            **sidechain_wire(sidechain),
            "link": LATE_AGENT_ID_LINK,
            "parent_tool_use_id": parent_tool_use_id,
        },
        "truncated": False,
    }


def sidechain_wire(sidechain: SidechainConversation) -> dict[str, Any]:
    # Sidechain turns carry no index of their own; they are addressed by position within `turns`.
    return {
        "agent_id": sidechain.agent_id,
        "agent_type": sidechain.agent_type,
        "link": sidechain.link,
        "turns": [turn_wire(t, i) for i, t in enumerate(sidechain.turns)],
        # Only `_late_sidechain_wire` overrides this; written explicit here for the same reason
        # `tool_wire`'s own `output_patch` is — see there.
        "parent_tool_use_id": None,
    }


def record_envelope(
    segment: TranscriptSegmentState, batch: TranscriptBatch, *, turn_range_start: int, turn_range_end: int
) -> dict[str, Any]:
    return {
        "segment_id": segment.segment_id,
        "chunk_id": segment.chunk_id,
        "node_id": segment.node_id,
        "epoch": segment.epoch,
        "spawn_generation": segment.generation,
        "turn_range_start": turn_range_start,
        "turn_range_end": turn_range_end,
        "final": False,
        "harness_id": segment.harness_id,
        "normalizer_version": batch.normalizer_version,
        "harness_version": batch.harness_version,
        "model": segment.model,
        "effort": segment.effort,
        "spawn_cwd": segment.spawn_cwd,
        "record_truncated": False,
        "supersedes": segment.supersedes,
        "turns": [],
    }


def record_overhead(
    segment: TranscriptSegmentState, batch: TranscriptBatch, *, turn_range_start: int, turn_count: int
) -> int:
    """The envelope's serialized cost with BOTH range fields at the widest value any group
    here can claim — they are decimal integers, and one measurement budgets every group, so
    widening only one still under-counts a later group's other field. Under-count those
    digits and a group packs to exactly the cap, lands over it, and is shrunk — for tiny
    turns with nothing shrinkable, emptied outright."""
    widest = turn_range_start + turn_count
    envelope = record_envelope(segment, batch, turn_range_start=widest, turn_range_end=widest)
    return len(json.dumps(envelope).encode("utf-8"))


#: `json.dumps` separates array items with `", "` — real for every turn but a group's first.
ARRAY_SEPARATOR_BYTES = 2

#: A group's fitting outcome: `"ok"` as read, `"shrunk"` fit only after `_shrink_to_cap`,
#: `"unshippable"` stayed over cap even shrunk to nothing.
_GroupOutcome = Literal["ok", "shrunk", "unshippable"]


def _parent_of(sidechain: SidechainConversation, parents: Mapping[str, str]) -> str | None:
    """The ``tool_use_id`` of the call that spawned ``sidechain``, or ``None`` when nothing
    ever named the pair — the one case still dropped and warned about."""
    return parents.get(sidechain.agent_id) if sidechain.agent_id is not None else None


def _linkable(batch: TranscriptBatch, parents: Mapping[str, str]) -> bool:
    return any(_parent_of(sc, parents) is not None for sc in batch.unlinked_sidechains)


@domain_model
@dataclass(frozen=True)
class _BuiltRecords:
    """:func:`_build_records`'s return. ``turn_count`` is the SHIPPED count — real turns plus
    the synthesized late-link ones — which is what the next window's range starts at."""

    records: list[dict[str, Any]]
    any_shrunk: bool
    any_unshippable: bool
    turn_count: int


def _build_records(
    segment: TranscriptSegmentState,
    batch: TranscriptBatch,
    turn_range_start: int,
    *,
    record_max_bytes: int = TRANSCRIPT_RECORD_MAX_BYTES,
    parents: Mapping[str, str] | None = None,
) -> _BuiltRecords:
    """Greedily pack this window's turns into ``record_max_bytes``-or-smaller records,
    closing a group once the next turn's estimated cost would push it over cap; each
    closed group's REAL size is then verified (and shrunk/emptied if needed). A turn whose
    own cost alone exceeds the cap forms a group of one, scoping any fallback to it alone."""
    wire_turns = [turn_wire(t, turn_range_start + i) for i, t in enumerate(batch.turns)]
    wire_turns += _late_link_wires(batch, turn_range_start + len(wire_turns), parents or {})
    turn_costs = [len(json.dumps(wt).encode("utf-8")) for wt in wire_turns]
    overhead = record_overhead(segment, batch, turn_range_start=turn_range_start, turn_count=len(wire_turns))

    records: list[dict[str, Any]] = []
    outcomes: list[_GroupOutcome] = []

    def close_group(start: int, end: int) -> None:
        record = record_envelope(
            segment, batch, turn_range_start=turn_range_start + start, turn_range_end=turn_range_start + end - 1
        )
        record["turns"] = wire_turns[start:end]
        payload = json.dumps(record)
        outcome: _GroupOutcome = "ok"
        if len(payload.encode("utf-8")) > record_max_bytes:
            record = _shrink_to_cap(record, record_max_bytes)
            record["record_truncated"] = True
            payload = json.dumps(record)
            outcome = "shrunk"
            if len(payload.encode("utf-8")) > record_max_bytes:
                # Every shrinkable field here is already empty — ship an empty slice over
                # just THIS group's claimed range, gapless, not the whole batch's.
                record["turns"] = []
                record["record_truncated"] = True
                outcome = "unshippable"
        records.append(record)
        outcomes.append(outcome)

    group_start = 0
    running = overhead
    for i, cost in enumerate(turn_costs):
        separator = ARRAY_SEPARATOR_BYTES if group_start < i else 0
        if group_start < i and running + separator + cost > record_max_bytes:
            close_group(group_start, i)
            group_start = i
            running = overhead
            separator = 0
        running += separator + cost
    close_group(group_start, len(wire_turns))

    return _BuiltRecords(records, "shrunk" in outcomes, "unshippable" in outcomes, len(wire_turns))


#: Safety valve on the proportional shrink below — real convergence takes 1-3 passes; this
#: only bounds pathological cases (heavy unicode escaping, many tiny fields) from looping.
_SHRINK_MAX_PASSES = 20

#: Margin applied to the target size a pass cuts down to, not the cut fraction.
_SHRINK_OVERCUT = 1.15


def _flat_turns(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every turn in ``turns``, plus every turn nested under a sidechain — a sidechain
    turn's own text is exactly as shrinkable as its parent's."""
    flat: list[dict[str, Any]] = []
    for turn in turns:
        flat.append(turn)
        sidechain = turn.get("sidechain")
        if sidechain is not None:
            flat.extend(_flat_turns(sidechain["turns"]))
    return flat


#: A shrink candidate: ``(value_holder, field, marker_holder, marker_field)`` — the holder
#: is a ``dict`` or ``list``, both indexed the same way via ``holder[field]``.
_ShrinkCandidate = tuple[Any, Any, dict[str, Any], str]


def _walk_shrinkable_strings(
    container: object, marker_holder: dict[str, Any], marker_field: str, candidates: list[_ShrinkCandidate]
) -> None:
    """Recurse into nested ``dict``/``list`` containers, collecting every string leaf as a
    shrinkable candidate — e.g. ``MultiEdit.edits``, a list of ``{old_string,
    new_string}`` dicts, not a flat top-level string. Every leaf under one tool's ``input``
    shares that tool's one ``input_truncated`` marker."""
    items: list[tuple[object, object]]
    table, listed = as_table(container), as_list(container)
    if table is not None:
        items = list(table.items())
    elif listed is not None:
        items = list(enumerate(listed))
    else:
        return
    for key, value in items:
        if isinstance(value, str) and value:
            candidates.append((container, key, marker_holder, marker_field))
        elif as_table(value) is not None or as_list(value) is not None:
            _walk_shrinkable_strings(value, marker_holder, marker_field, candidates)


def _shrink_candidates(record: dict[str, Any]) -> list[_ShrinkCandidate]:
    """Every shrinkable ``(value_holder, field, marker_holder, marker_field)`` quadruple
    still carrying text: a turn's own ``text``, a tool call's ``output``, and every
    string leaf nested anywhere under its ``input`` or its own ``input_unparsed``.
    The marker location can differ from the value's: every leaf under one tool's ``input``
    shares that one tool-level ``input_truncated`` flag."""
    candidates: list[_ShrinkCandidate] = []
    for turn in _flat_turns(record["turns"]):
        if turn.get("text"):
            candidates.append((turn, "text", turn, "truncated"))
        tool = turn.get("tool")
        if tool is None:
            continue
        if tool.get("output"):
            candidates.append((tool, "output", tool, "output_truncated"))
        input_ = tool.get("input")
        if as_table(input_) is not None:
            _walk_shrinkable_strings(input_, tool, "input_truncated", candidates)
        if tool.get("input_unparsed"):
            candidates.append((tool, "input_unparsed", tool, "input_truncated"))
    return candidates


def _byte_cost(text: str) -> int:
    """A string's cost in the unit ``_shrink_to_cap`` measures overshoot in: ``json.dumps``-escaped
    bytes, not raw ``len()``. Under ``ensure_ascii=True`` a non-ASCII character costs several
    encoded bytes but one ``len()`` unit, and mixing the two clamps ``keep_fraction`` to 0.0.
    The +2 for the surrounding quotes overcounts every candidate equally."""
    return len(json.dumps(text))


def _shrink_to_cap(record: dict[str, Any], record_max_bytes: int = TRANSCRIPT_RECORD_MAX_BYTES) -> dict[str, Any]:
    """Shrink turn text and tool-output fields in place — including nested sidechain turns —
    until the serialized record fits the per-record cap. Never drops a turn: every
    shrinkable field is cut proportionally to its share of the overshoot, not just the single
    largest one, so a batch with many oversized fields converges in a few passes (a
    still-over-cap result is the caller's own :attr:`TruncationReason.RECORD_UNSHIPPABLE`)."""
    for _ in range(_SHRINK_MAX_PASSES):
        size = len(json.dumps(record).encode("utf-8"))
        if size <= record_max_bytes:
            break
        candidates = _shrink_candidates(record)
        shrinkable = sum(_byte_cost(holder[field]) for holder, field, _, _ in candidates)
        if not candidates or shrinkable == 0:
            break  # nothing left to shrink; the cap stays exceeded by structure alone
        # A window many times over cap still keeps the fraction the budget allows, rather
        # than emptying every field in the first pass.
        overshoot = size - int(record_max_bytes / _SHRINK_OVERCUT)
        keep_fraction = max(0.0, (shrinkable - overshoot) / shrinkable)
        for holder, field, marker_holder, marker_field in candidates:
            text = holder[field]
            new_len = int(len(text) * keep_fraction)
            if new_len < len(text):
                holder[field] = text[:new_len]
                marker_holder[marker_field] = True
    return record
