"""The forge-status projection — a periodic, best-effort sweep, gated by an in-memory probe.

The hub is truth; the forge carries a one-way reflection as labels, writing only diffs against the
forge's discovered markers. The store remembers which sources the sweep annotates, so a departing
source has its labels cleared once; a fresh process runs full, and the floor bounds forge-side drift."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Literal, Protocol

from structlog.contextvars import bound_contextvars

from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import (
    IReadWorkRefsCorpus,
    TenantWorkRef,
    WorkRefsSignature,
    live_work_ref_statuses,
)
from winter_fleet.hub.domain.chunk.ports.work_sources import (
    IBoundWorkAnnotators,
    IWorkAnnotator,
    IWorkAnnotators,
    WorkAnnotateError,
    WorkAnnotateRefusal,
)
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.kernel.forge_refusals import forge_auth_refused_detail, refusal_sentence
from winter_fleet.hub.domain.kernel.tenant_fault import TenantFault
from winter_fleet.hub.tenancy import TenantClosed, TenantId, UnknownTenant

_log = get_logger("winter_fleet.hub.forge_status")

MarkerAction = Literal["set", "clear", "skip"]

_SOURCE_SKIPPED: EventLogKind = "forge-status-source-skipped"
_AUTH_REFUSED: EventLogKind = "forge-auth-refused"

#: The full-pass floor, in sweep intervals — how long forge-side drift may outlive a skipped pass.
FULL_PASS_FLOOR_INTERVALS = 5


def marker_action(desired: WorkStatusMarker | None, actual: frozenset[WorkStatusMarker]) -> MarkerAction:
    """What a ref's labels need: cleared when the hub shows nothing for it but the forge carries a
    marker, set when the forge carries anything but exactly the desired marker, else nothing."""
    if desired is None:
        return "clear" if actual else "skip"
    return "skip" if actual == frozenset({desired}) else "set"


def departed(previous: Iterable[str], annotating: Iterable[str]) -> list[str]:
    """The sources remembered as annotated that are no longer annotating, in name order."""
    return sorted(set(previous) - set(annotating))


@domain_model
@dataclass(frozen=True)
class AnnotationProbe:
    """Everything that can move what the sweep writes for one tenant without a floor elapsing: the
    tenant's live work-ref inputs and its latest work-source configuration change."""

    work_refs: WorkRefsSignature
    source_change: int | None


#: A tenant holding none of the rows the work-refs probe counts.
_NO_ROWS = WorkRefsSignature(marks=())


def annotation_due(
    last_probe: AnnotationProbe | None,
    probe: AnnotationProbe,
    last_full_pass_at: datetime | None,
    now: datetime,
    floor: timedelta,
) -> bool:
    """A pass runs when the probe changed since the last converged pass, or ``floor`` has elapsed
    since it — always for a process that has converged none."""
    if last_full_pass_at is None or now - last_full_pass_at >= floor:
        return True
    return probe != last_probe


@domain_model
@dataclass(frozen=True)
class AnnotationMemoryChange:
    """One write to the remembered annotating set. A source entering is remembered before its first
    label write; a departed source is forgotten only once its clear finishes — the two halves are
    separate changes, made at the points the sweep writes them."""

    entered: tuple[str, ...] = ()
    left: tuple[str, ...] = ()

    @classmethod
    def on_entry(cls, remembered: Iterable[str], annotating: Iterable[str]) -> AnnotationMemoryChange:
        return cls(entered=tuple(sorted(set(annotating) - set(remembered))))

    @classmethod
    def on_departure(cls, leaving: Iterable[str], unfinished: Iterable[str]) -> AnnotationMemoryChange:
        return cls(left=tuple(sorted(set(leaving) - set(unfinished))))


class IReadAnnotatedSources(Protocol):
    """The store's read of the work sources this hub annotates."""

    def annotated_sources(self) -> frozenset[str]:
        """Every source this hub counts as annotated — its labels owed a clear on departure."""
        ...


class IWriteAnnotatedSources(IReadAnnotatedSources, Protocol):
    """The store's memory of the work sources this hub annotates, read and written."""

    def record_annotated_sources(self, *, entered: Sequence[str], left: Sequence[str], at: datetime) -> None:
        """Remember ``entered`` as annotated and forget ``left``, as of ``at``."""
        ...


@domain_model
@dataclass
class AnnotationTally:
    """One forge-status pass's counts, across every tenant it acted in."""

    written: int = 0
    cleared: int = 0
    failed: int = 0
    considered: int = 0
    sources_skipped: list[str] = field(default_factory=list[str])


class TenantAnnotation:
    """One tenant's half of the forge-status pass, per opted-in work source of that tenant: the
    desired-vs-actual marker diff, writing only the gap, and the one-shot clear of each source that
    left its configuration. ``facts``, ``work_sources``, ``memory`` and ``events`` all serve that one tenant."""

    def __init__(
        self,
        *,
        facts: IReadChunkFactsRepository,
        work_sources: IWorkAnnotators,
        memory: IWriteAnnotatedSources,
        events: EventLogService,
        clock: IClock,
    ) -> None:
        self._facts = facts
        self._work_sources = work_sources
        self._memory = memory
        self._events = events
        self._clock = clock

    def annotating(self) -> Sequence[str]:
        """The tenant's sources annotating now, read from its configuration."""
        return self._work_sources.annotating_ids()

    def reconcile(
        self,
        tenant: TenantId,
        annotating: Sequence[str],
        rows: Callable[[], Sequence[TenantWorkRef]],
        tally: AnnotationTally,
        outages: set[str],
    ) -> bool:
        """Reconcile each of ``annotating`` — the tenant's sources annotating now — against ``rows``,
        ``tenant``'s live work refs, read only when the tenant has a source to reconcile, and clear
        each departed one, counting into ``tally``; whether the tenant converged. ``outages`` is the
        tenant's sources whose skip is already announced: a skip outside it is announced and joins it,
        a source read again leaves it, and one no longer reconciled here is forgotten."""
        remembered = self._memory.annotated_sources()
        leaving = departed(remembered, annotating)
        outages.intersection_update({*annotating, *leaving})
        if not annotating and not leaving:
            return True
        self._remember(AnnotationMemoryChange.on_entry(remembered, annotating))
        desired = live_work_ref_statuses(rows(), {tenant: self._facts.load_live_statuses()})
        work_sources = self._work_sources.bindings({*annotating, *leaving})
        skipped_before = len(tally.sources_skipped)
        failed_before = tally.failed
        for name in annotating:
            try:
                annotator = work_sources.annotator(name)
            except WorkAnnotateError as exc:
                self._refused_build(work_sources, name, exc)
                self._skipped(work_sources, name, outages, tally)
                continue
            if annotator is None:  # pragma: no cover - annotating_ids() only names built ones
                continue
            if _reconcile(name, annotator, desired, tally, partial(self._refused, work_sources, name)) is None:
                self._skipped(work_sources, name, outages, tally)
            else:
                outages.discard(name)
        unfinished: list[str] = []
        for name in leaving:
            try:
                clearer = work_sources.label_clearer(name)
            except WorkAnnotateError as exc:
                self._refused_build(work_sources, name, exc)
                self._skipped(work_sources, name, outages, tally)
                unfinished.append(name)
                continue
            if clearer is None:
                _log.warning("forge-status source left config; its labels are not cleared", source=name)
                outages.discard(name)
                continue
            failed = _reconcile(name, clearer, {}, tally, partial(self._refused, work_sources, name))
            if failed is None:
                self._skipped(work_sources, name, outages, tally)
            else:
                outages.discard(name)
            if failed != 0:
                unfinished.append(name)
        self._remember(AnnotationMemoryChange.on_departure(leaving, unfinished))
        return len(tally.sources_skipped) == skipped_before and tally.failed == failed_before and not unfinished

    def _refused_build(self, work_sources: IBoundWorkAnnotators, name: str, exc: WorkAnnotateError) -> None:
        """Record the refusal of the credential the source keyed ``name`` is built on; any other failure is the
        pass's fault."""
        if exc.refusal is None:
            raise exc
        self._refused(work_sources, name, exc.refusal)

    def _skipped(
        self, work_sources: IBoundWorkAnnotators, name: str, outages: set[str], tally: AnnotationTally
    ) -> None:
        tally.sources_skipped.append(name)
        if name not in outages:
            self._announce_skipped(work_sources, name)
            outages.add(name)

    def _announce_skipped(self, work_sources: IBoundWorkAnnotators, name: str) -> None:
        """Record the first skip of an outage of the source keyed ``name`` in this tenant's event log."""
        label = work_sources.source_label(name)
        self._events.record(
            kind=_SOURCE_SKIPPED,
            runner_id=None,
            chunk_id=None,
            project_id=None,
            lease_id=None,
            node_name=None,
            message=f"forge-status labels skipped for work source {label}: its forge could not be read",
            detail={"source": label, "work_source_id": name},
            at=self._clock.now(),
        )

    def _refused(self, work_sources: IBoundWorkAnnotators, name: str, refusal: WorkAnnotateRefusal) -> None:
        """Record that the forge refused the credential of the source keyed ``name`` in this tenant's event log."""
        label = work_sources.source_label(name)
        self._events.record(
            kind=_AUTH_REFUSED,
            runner_id=None,
            chunk_id=None,
            project_id=None,
            lease_id=None,
            node_name=None,
            message=(
                f"forge-status labels for work source {label} were refused: "
                f"{refusal_sentence(refusal.classified.refusal)}"
            ),
            detail=forge_auth_refused_detail(refusal.classified, forge_id=refusal.forge_id, work_source_id=name),
            at=self._clock.now(),
        )

    def _remember(self, change: AnnotationMemoryChange) -> None:
        if change.entered or change.left:
            self._memory.record_annotated_sources(entered=change.entered, left=change.left, at=self._clock.now())


class TenantAnnotations:
    """Each open tenant's :class:`TenantAnnotation`, and the open tenants' ids, through the typed tenant accessors the
    process root binds over its tenant scopes and open tenants once they are built; it refuses a tenant as that
    tenant's scope refuses."""

    def __init__(self) -> None:
        self._open: Callable[[TenantId], TenantAnnotation] | None = None
        self._every: Callable[[], Iterable[TenantId]] | None = None

    def bind(self, open: Callable[[TenantId], TenantAnnotation], every: Callable[[], Iterable[TenantId]]) -> None:
        self._open = open
        self._every = every

    def __call__(self, tenant: TenantId) -> TenantAnnotation:
        assert self._open is not None  # bound by the process root before the process is handed out
        return self._open(tenant)

    def every(self) -> Iterable[TenantId]:
        """Every open tenant's id."""
        assert self._every is not None  # bound by the process root before the process is handed out
        return self._every()


class LiveAnnotationInterval:
    """The forge-status pass's interval in seconds, read live: what bounds how stale a skipped pass may leave the
    forge."""

    def __init__(self, read: Callable[[], int]) -> None:
        self._read = read

    def seconds(self) -> int:
        return self._read()


class AnnotationReconciler:
    """The forge-status pass, one per hub. Holds, in memory only, each tenant's probe, last converged
    instant and sources in a read outage (a skip is announced once per outage; a restart announces a
    standing one again), so a tenant is due on its own state alone (``bzh:pass-isolates-tenants``);
    ``full_pass_floor`` bounds how stale a skipped pass can leave the forge."""

    def __init__(
        self,
        *,
        corpus: IReadWorkRefsCorpus,
        tenants: Callable[[], Iterable[TenantId]],
        tenant: Callable[[TenantId], TenantAnnotation],
        clock: IClock,
        full_pass_floor: timedelta | Callable[[], timedelta],
    ) -> None:
        self._corpus = corpus
        self._tenants = tenants
        self._tenant = tenant
        self._clock = clock
        self._full_pass_floor = full_pass_floor
        self._converged: dict[TenantId, tuple[AnnotationProbe, datetime]] = {}
        self._outages: dict[TenantId, set[str]] = {}

    def sweep(self) -> None:
        """One reconciliation pass over every due tenant (never converged, floor elapsed, or probe
        changed); the corpus is read once, only when some tenant is due, and of the due tenants alone. A closed
        tenant is skipped and a fault in one tenant's half is caught at that tenant; only a converged tenant
        records its probe, so any other is retried alone next pass."""
        tenants = sorted(self._tenants())
        signatures = self._corpus.live_work_refs_signature()
        probes = {tenant: _probe(tenant, signatures) for tenant in tenants}
        now = self._clock.now()
        floor = self._floor()
        self._converged = {tenant: state for tenant, state in self._converged.items() if tenant in probes}
        self._outages = {tenant: names for tenant, names in self._outages.items() if tenant in probes}
        due = [tenant for tenant in tenants if self._is_due(tenant, probes[tenant], now, floor)]
        if not due:
            _log.info("forge-status sweep skipped", reason="probe unchanged", tenants_skipped=len(tenants))
            return
        unconverged: list[TenantId] = []
        corpus = _PassCorpus(self._corpus, due)
        tally = AnnotationTally()
        reconciled = 0
        for tenant in due:
            with bound_contextvars(tenant_id=tenant):
                try:
                    half = self._open(tenant)
                except (TenantClosed, UnknownTenant):
                    continue
                if isinstance(half, TenantFault):
                    unconverged.append(tenant)
                else:
                    try:
                        converged = self._converge(tenant, half, probes[tenant], now, corpus, tally)
                    except (TenantClosed, UnknownTenant):
                        _log.info("forge-status sweep skipped a closed tenant")
                        continue
                    if converged is True:
                        reconciled += 1
                    else:
                        unconverged.append(tenant)
        _log.info(
            "forge-status sweep completed",
            written=tally.written,
            cleared=tally.cleared,
            skipped=tally.considered - tally.written - tally.cleared - tally.failed,
            failed=tally.failed,
            sources_skipped=tally.sources_skipped,
            tenants_reconciled=reconciled,
            tenants_skipped=len(tenants) - len(due),
            tenants_unconverged=sorted(unconverged),
        )

    def sweep_tenant(self, tenant: TenantId) -> TenantFault | None:
        """:meth:`sweep` narrowed to ``tenant``: the same probe, its corpus read narrowed to ``tenant``,
        and only ``tenant``'s convergence entry touched; a tenant not due is skipped. Its fault is
        returned; a closed tenant's refusal propagates."""
        with bound_contextvars(tenant_id=tenant):
            probe = _probe(tenant, self._corpus.live_work_refs_signature())
            now = self._clock.now()
            if not self._is_due(tenant, probe, now, self._floor()):
                _log.info("forge-status sweep skipped", reason="probe unchanged", tenants_skipped=1)
                return None
            half = self._open(tenant)
            if isinstance(half, TenantFault):
                return half
            tally = AnnotationTally()
            converged = self._converge(tenant, half, probe, now, _PassCorpus(self._corpus, [tenant]), tally)
            _log.info(
                "forge-status sweep completed",
                written=tally.written,
                cleared=tally.cleared,
                skipped=tally.considered - tally.written - tally.cleared - tally.failed,
                failed=tally.failed,
                sources_skipped=tally.sources_skipped,
                converged=converged is True,
            )
            return converged if isinstance(converged, TenantFault) else None

    def _open(self, tenant: TenantId) -> _Opened | TenantFault:
        """Open ``tenant``'s half and read its annotating sources; a closed tenant's refusal propagates."""
        try:
            half = self._tenant(tenant)
            return half, half.annotating()
        except (TenantClosed, UnknownTenant):
            raise
        except Exception as exc:
            _log.warning("forge-status sweep could not open a tenant", fault=repr(exc))
            return TenantFault.of(exc)

    def _converge(
        self,
        tenant: TenantId,
        opened: _Opened,
        probe: AnnotationProbe,
        now: datetime,
        corpus: _PassCorpus,
        tally: AnnotationTally,
    ) -> bool | TenantFault:
        """Reconcile ``tenant`` alone and record its probe when it converged; its fault, or whether it
        converged. A closed tenant's refusal propagates."""
        try:
            half, annotating = opened
            outages = self._outages.setdefault(tenant, set())
            converged = half.reconcile(tenant, annotating, partial(corpus.rows_of, tenant), tally, outages)
        except (TenantClosed, UnknownTenant):
            raise
        except Exception as exc:
            _log.warning("forge-status sweep failed for a tenant", fault=repr(exc))
            return TenantFault.of(exc)
        if converged:
            self._converged[tenant] = (probe, now)
        return converged

    def _floor(self) -> timedelta:
        return self._full_pass_floor() if callable(self._full_pass_floor) else self._full_pass_floor

    def _is_due(self, tenant: TenantId, probe: AnnotationProbe, now: datetime, floor: timedelta) -> bool:
        last_probe, last_full_pass_at = self._converged.get(tenant, (None, None))
        return annotation_due(last_probe, probe, last_full_pass_at, now, floor)


#: One tenant's opened half and the sources it annotates now.
_Opened = tuple[TenantAnnotation, Sequence[str]]


def _probe(tenant: TenantId, signatures: Mapping[TenantId, WorkRefsSignature]) -> AnnotationProbe:
    """``tenant``'s probe, from a pass's hub-wide signature read."""
    signature = signatures.get(tenant, _NO_ROWS)
    return AnnotationProbe(work_refs=signature, source_change=signature.source_change)


class _PassCorpus:
    """One pass's read of its ``tenants``' corpus, made once, on first use, and handed out per tenant."""

    def __init__(self, corpus: IReadWorkRefsCorpus, tenants: Collection[TenantId]) -> None:
        self._corpus = corpus
        self._tenants = tenants
        self._by_tenant: dict[TenantId, list[TenantWorkRef]] | None = None

    def rows_of(self, tenant: TenantId) -> list[TenantWorkRef]:
        if self._by_tenant is None:
            self._by_tenant = {}
            for row in self._corpus.live_work_refs(self._tenants):
                self._by_tenant.setdefault(row.tenant, []).append(row)
        return self._by_tenant.get(tenant, [])


def _reconcile(
    name: str,
    annotator: IWorkAnnotator,
    desired: Mapping[WorkRef, ChunkStatus],
    tally: AnnotationTally,
    refused: Callable[[WorkAnnotateRefusal], None],
) -> int | None:
    """Write the gap between ``desired`` and what ``name``'s forge carries; how many writes
    failed, or ``None`` when its markers could not be read. The first call the forge refuses the
    source's credential on reaches ``refused``, once per pass however many it refuses."""
    reported = False

    def failed_with(exc: WorkAnnotateError) -> None:
        nonlocal reported
        if exc.refusal is not None and not reported:
            reported = True
            refused(exc.refusal)

    try:
        actual = annotator.marked_refs()
    except WorkAnnotateError as exc:
        failed_with(exc)
        return None
    failed = 0
    source_refs: set[WorkRef] = {ref for ref in set(desired) | set(actual) if ref.source == name}
    tally.considered += len(source_refs)
    for ref in source_refs:
        desired_marker = WorkStatusMarker.of(desired[ref]) if ref in desired else None
        try:
            match marker_action(desired_marker, actual.get(ref, frozenset())):
                case "clear":
                    annotator.clear_status(ref)
                    tally.cleared += 1
                case "set":
                    assert desired_marker is not None
                    annotator.set_status(ref, desired_marker)
                    tally.written += 1
                case "skip":
                    pass
        except WorkAnnotateError as exc:
            failed_with(exc)
            failed += 1
    tally.failed += failed
    return failed
