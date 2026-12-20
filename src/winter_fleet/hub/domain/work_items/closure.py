"""The close-intent drain sweep: retires pending ``close_intents`` rows, a bounded number per pass.
Dependency-free
(``bzh:domain-core``): every collaborator is an injected Protocol, so :meth:`sweep` is one
complete, directly-callable step (``bzh:steppable-loop``); ground is
``blizzard-context:/architecture/crash-correctness/hub.md``'s own."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from structlog.contextvars import bound_contextvars

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.event_log import EventLogKind
from winter_fleet.foundation.lane_retry import backoff_delay
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.delivery_read import DeliverySources, DeliveryTrace, board_chunk_url
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.model import Chunk, PendingCloseIntent, WorkItemCloseOutcome
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.chunk.ports.commit_links import ILandedCommitLinks, no_commit_link
from winter_fleet.hub.domain.chunk.ports.delivery import IWriteChunkDeliveryRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkClosers, WorkCloseError, WorkItemGoneError
from winter_fleet.hub.domain.kernel.tenant_fault import TenantFault
from winter_fleet.hub.domain.projects.repo_config import ProjectRepoConfigs
from winter_fleet.hub.domain.sweeps.fair_share import fair_share
from winter_fleet.hub.tenancy import TenantClosed, TenantId, UnknownTenant

_log = get_logger("winter_fleet.hub.work_closure")

# The close-intent outbox's second window — the forge close returned but the
# atomic record-and-retire write hasn't landed yet; recovered by a re-attempt next pass.
_CP_CLOSE_AFTER_CLOSE_BEFORE_RECORD = crashpoint(
    "close.after-close.before-record",
    "the close attempt returned; its outcome is not yet recorded and the intent is not yet retired",
)

_EVENT_CLOSED: EventLogKind = "work-item-closed"
_EVENT_CLOSE_FAILED: EventLogKind = "work-item-close-failed"
_EVENT_CLOSE_SKIPPED: EventLogKind = "work-item-close-skipped"
NO_CLOSER_REASON = "no closer bound for source"

#: Exponential growth stops here; a longer sweep interval still sets the minimum delay.
CLOSE_DRAIN_BACKOFF_CAP_SECONDS = 3600
#: The most due intents one pass attempts — the rest wait for the next pass, in the read's order.
CLOSE_DRAIN_PASS_LIMIT = 100


def close_intent_is_due(
    now: datetime,
    *,
    interval_seconds: int,
    attempt_count: int | None,
    last_attempt_at: datetime | None,
    resume_at: datetime | None,
) -> bool:
    """Never before ``resume_at``, the newest deferral's resume time; otherwise due with no prior
    attempt at all, else once ``backoff_delay(n, base, cap)`` has passed since the last one — a
    pure domain rule (``bzh:domain-core``)."""
    if resume_at is not None and now < resume_at:
        return False
    if not attempt_count or last_attempt_at is None:
        return True
    elapsed = now - last_attempt_at
    if interval_seconds >= CLOSE_DRAIN_BACKOFF_CAP_SECONDS:
        # Compare whole seconds without constructing a potentially unrepresentable timedelta.
        return elapsed // timedelta(seconds=1) >= interval_seconds
    threshold = backoff_delay(
        attempt_count,
        timedelta(seconds=interval_seconds),
        timedelta(seconds=CLOSE_DRAIN_BACKOFF_CAP_SECONDS),
    )
    return elapsed >= threshold


class CloseIntentState(StrEnum):
    """A close intent's lifecycle. Enqueued ``pending``; a ``failed`` attempt leaves it
    ``backing-off``, re-attempted once due; a missing closer retires it as ``skipped``; a
    terminal outcome ``retired`` it, never re-attempted and never re-enqueued for that ref."""

    PENDING = "pending"
    BACKING_OFF = "backing-off"
    RETIRED = "retired"

    @classmethod
    def after(cls, outcome: WorkItemCloseOutcome) -> CloseIntentState:
        """The state one attempt's ``outcome`` leaves its intent in."""
        return _STATE_AFTER[outcome]


_STATE_AFTER: Mapping[WorkItemCloseOutcome, CloseIntentState] = {
    WorkItemCloseOutcome.CLOSED: CloseIntentState.RETIRED,
    WorkItemCloseOutcome.GONE: CloseIntentState.RETIRED,
    WorkItemCloseOutcome.SKIPPED: CloseIntentState.RETIRED,
    WorkItemCloseOutcome.FAILED: CloseIntentState.BACKING_OFF,
}

#: The outcomes that retire an intent.
TERMINAL_CLOSE_OUTCOMES: frozenset[WorkItemCloseOutcome] = frozenset(
    outcome for outcome in WorkItemCloseOutcome if CloseIntentState.after(outcome) is CloseIntentState.RETIRED
)


@domain_model
@dataclass(frozen=True)
class CloseEvent:
    """The event-log entry one recorded close outcome announces."""

    kind: EventLogKind
    message: str
    detail: dict[str, str | None] | None


def close_event(label: str, outcome: WorkItemCloseOutcome, reason: str | None) -> CloseEvent:
    """Announce closure, failure, or terminal skip with the outcome's own event kind.
    ``label`` is the ref as its source displays it now."""
    if outcome is WorkItemCloseOutcome.CLOSED:
        return CloseEvent(kind=_EVENT_CLOSED, message=f"closed {label}", detail=None)
    if outcome is WorkItemCloseOutcome.SKIPPED:
        return CloseEvent(
            kind=_EVENT_CLOSE_SKIPPED,
            message=f"skipped closing {label}: {reason}",
            detail={"outcome": outcome.value, "reason": reason},
        )
    return CloseEvent(
        kind=_EVENT_CLOSE_FAILED,
        message=f"failed to close {label}: {reason}",
        detail={"outcome": outcome.value, "reason": reason},
    )


@domain_model
@dataclass(frozen=True)
class TenantCloseIntent:
    """One row of the close drain's hub-wide corpus: a pending intent and the tenant it belongs to."""

    tenant: TenantId
    intent: PendingCloseIntent


class IReadCloseIntentCorpus(Protocol):
    """The open tenants' pending close intents."""

    def pending_close_intents(self, tenants: Collection[TenantId] | None = None) -> Sequence[TenantCloseIntent]:
        """The pending intents whose chunk is neither grouped away nor deleted, with their attempt history,
        in intent order, whether due or not, of every open tenant (``None``) or of the open tenants among
        ``tenants``; an empty collection reads nothing."""
        ...


class CloseIntentDrainer:
    """One tenant's half of the close drain: retires the due intents a pass hands it through each
    ref's own source binding, recording each attempt's outcome. Its ``delivery``, ``artifacts``,
    ``events`` and ``work_sources`` all serve that one tenant."""

    def __init__(
        self,
        *,
        delivery: IWriteChunkDeliveryRepository,
        artifacts: IReadChunkArtifactsRepository,
        chunks: IReadChunkRecordRepository,
        events: EventLogService,
        work_sources: IWorkClosers,
        clock: IClock,
        commit_links: ILandedCommitLinks,
        repo_configs: ProjectRepoConfigs,
        public_url: str | None = None,
    ) -> None:
        self._commit_links = commit_links
        self._repo_configs = repo_configs
        self._delivery = delivery
        self._artifacts = artifacts
        self._public_url = public_url
        self._chunks = chunks
        self._events = events
        self._work_sources = work_sources
        self._clock = clock

    def _traces(self, chunk_ids: set[str], records: Sequence[Chunk]) -> dict[str, DeliveryTrace | None]:
        """One batched delivery read, and one batched commit-link read over ``records``, for the tenant's share of
        the pass (``bzh:bulk-reconstitution``)."""
        if not chunk_ids:
            return {}
        sources = self._artifacts.delivery_sources_for(sorted(chunk_ids))
        links = self._commit_links.for_chunks(
            records, self._repo_configs.resolve((chunk.project_id for chunk in records), with_forges=True)
        )
        return {
            chunk_id: DeliveryTrace.of(
                chunk_id,
                sources.get(chunk_id, DeliverySources()),
                board_url=board_chunk_url(self._public_url, chunk_id),
                commit_link=links.get(chunk_id, no_commit_link),
            )
            for chunk_id in chunk_ids
        }

    def drain(self, due: Sequence[PendingCloseIntent], tally: CloseDrainTally) -> None:
        """Attempt each of ``due`` — this tenant's due intents, in intent order — counting each
        outcome into ``tally``. A per-ref failure is caught and counted rather than raised: a
        ``gone`` or ``failed`` outcome is itself an informative result."""
        chunk_ids = {intent.chunk_id for intent in due}
        records = self._chunks.get_many(sorted(chunk_ids)) if chunk_ids else {}
        traces = self._traces(chunk_ids, list(records.values()))
        projects = {chunk_id: chunk.project_id for chunk_id, chunk in records.items() if chunk.project_id is not None}
        work_sources = self._work_sources.bindings({intent.ref.source for intent in due})
        for intent in due:
            closer = work_sources.closer(intent.ref.source)
            if closer is None:
                tally.skipped += 1
                at = self._clock.now()
                wrote = self._delivery.record_work_item_closure(
                    intent.chunk_id,
                    pointer=intent.ref,
                    outcome=WorkItemCloseOutcome.SKIPPED,
                    reason=NO_CLOSER_REASON,
                    at=at,
                )
                if wrote:
                    event = close_event(
                        f"{intent.ref.source}#{intent.ref.ref}", WorkItemCloseOutcome.SKIPPED, NO_CLOSER_REASON
                    )
                    self._events.record(
                        kind=event.kind,
                        runner_id=None,
                        chunk_id=intent.chunk_id,
                        project_id=projects.get(intent.chunk_id),
                        lease_id=None,
                        node_name=None,
                        message=event.message,
                        detail={**(event.detail or {}), "source": intent.ref.source, "ref": intent.ref.ref},
                        at=at,
                    )
                continue
            at = self._clock.now()
            try:
                closer.close(intent.ref, trace=traces.get(intent.chunk_id))
                outcome, reason = WorkItemCloseOutcome.CLOSED, None
            except WorkItemGoneError as exc:
                outcome, reason = WorkItemCloseOutcome.GONE, str(exc)
            except WorkCloseError as exc:
                if exc.retry_after is not None:
                    tally.deferred += 1
                    # The forge's rate budget turned the close away: wait for its reset without
                    # spending backoff, and write no closure fact.
                    self._delivery.record_close_attempt_deferred(intent.intent_id, at=at, resume_at=exc.retry_after)
                    continue
                outcome, reason = WorkItemCloseOutcome.FAILED, str(exc)
            tally.count(outcome)
            _CP_CLOSE_AFTER_CLOSE_BEFORE_RECORD.reached()
            wrote = self._delivery.record_work_item_closure(
                intent.chunk_id, pointer=intent.ref, outcome=outcome, reason=reason, at=at
            )  # retires the intent too, in the same transaction, when the outcome is terminal
            if not wrote:
                continue  # a redelivered sweep already recorded this outcome
            event = close_event(work_sources.label(intent.ref), outcome, reason)
            self._events.record(
                kind=event.kind,
                runner_id=None,
                chunk_id=intent.chunk_id,
                project_id=projects.get(intent.chunk_id),
                lease_id=None,
                node_name=None,
                message=event.message,
                detail=event.detail,
                at=at,
            )


@domain_model
@dataclass
class CloseDrainTally:
    """One drain pass's outcome counts, across every tenant it acted in."""

    closed: int = 0
    gone: int = 0
    failed: int = 0
    skipped: int = 0
    deferred: int = 0

    def count(self, outcome: WorkItemCloseOutcome) -> None:
        if outcome is WorkItemCloseOutcome.CLOSED:
            self.closed += 1
        elif outcome is WorkItemCloseOutcome.GONE:
            self.gone += 1
        elif outcome is WorkItemCloseOutcome.SKIPPED:
            self.skipped += 1
        else:
            self.failed += 1


@domain_model
@dataclass(frozen=True)
class BoardPublicUrl:
    """The hub's public URL a close note links each chunk's board page under; ``None`` links none. Supplied by the
    config edge, which owns where the hub is served."""

    url: str | None


class CloseIntentDrainers:
    """Each tenant's :class:`CloseIntentDrainer`, through the typed tenant accessor the process root binds over its
    tenant scopes once they are built; it refuses a tenant as that tenant's scope refuses."""

    def __init__(self) -> None:
        self._open: Callable[[TenantId], CloseIntentDrainer] | None = None

    def bind(self, open: Callable[[TenantId], CloseIntentDrainer]) -> None:
        self._open = open

    def __call__(self, tenant: TenantId) -> CloseIntentDrainer:
        assert self._open is not None  # bound by the process root before the process is handed out
        return self._open(tenant)


class LiveCloseDrainInterval:
    """The retry base in seconds from the current pass or request."""

    def __init__(self, read: Callable[[], int]) -> None:
        self._read = read

    def seconds(self) -> int:
        return self._read()


class CloseDrainSweep:
    """The close drain's one pass per hub: reads every open tenant's pending intents once, keeps up to
    ``CLOSE_DRAIN_PASS_LIMIT`` due ones by :func:`fair_share`, and hands each tenant its share through
    its own :class:`CloseIntentDrainer`, so no intent is acted on in another tenant's scope and one
    tenant's burst or fault never changes another's share."""

    def __init__(
        self,
        *,
        interval: Callable[[], int],
        corpus: IReadCloseIntentCorpus,
        tenant: Callable[[TenantId], CloseIntentDrainer],
        clock: IClock,
    ) -> None:
        self._interval = interval
        self._corpus = corpus
        self._tenant = tenant
        self._clock = clock
        self._rotation = 0

    def sweep(self) -> None:
        """One drain pass over up to ``CLOSE_DRAIN_PASS_LIMIT`` due intents; a closed tenant is skipped and a
        fault in one tenant is caught there."""
        by_tenant = fair_share(self._due(), CLOSE_DRAIN_PASS_LIMIT, self._rotation)
        self._rotation += 1
        tally = CloseDrainTally()
        failed: list[TenantId] = []
        for tenant, intents in by_tenant.items():
            with bound_contextvars(tenant_id=tenant):
                try:
                    if self._drain(tenant, intents, tally) is not None:
                        failed.append(tenant)
                except (TenantClosed, UnknownTenant):
                    _log.info("close intent drain skipped a closed tenant", intents=len(intents))
        _log.info(
            "close intent drain sweep completed",
            closed=tally.closed,
            gone=tally.gone,
            failed=tally.failed,
            skipped=tally.skipped,
            deferred=tally.deferred,
            tenants=len(by_tenant),
            tenants_failed=sorted(failed),
        )

    def sweep_tenant(self, tenant: TenantId) -> TenantFault | None:
        """:meth:`sweep` narrowed to ``tenant``: its corpus read narrowed to ``tenant``, up to
        ``CLOSE_DRAIN_PASS_LIMIT`` of ``tenant``'s own due intents in intent order, and the rotation left unmoved.
        Its fault is returned; a closed tenant's refusal propagates."""
        with bound_contextvars(tenant_id=tenant):
            intents = self._due([tenant]).get(tenant, [])[:CLOSE_DRAIN_PASS_LIMIT]
            tally = CloseDrainTally()
            fault = self._drain(tenant, intents, tally) if intents else None
            _log.info(
                "close intent drain sweep completed",
                closed=tally.closed,
                gone=tally.gone,
                failed=tally.failed,
                skipped=tally.skipped,
                deferred=tally.deferred,
                tenant_failed=fault is not None,
            )
            return fault

    def _due(self, tenants: Collection[TenantId] | None = None) -> dict[TenantId, list[PendingCloseIntent]]:
        """The due intents of every open tenant (``None``) or of ``tenants``, in the corpus's order, from one read.

        The read outsizes ``CLOSE_DRAIN_PASS_LIMIT`` because due-ness is the domain's backoff filter
        (:func:`close_intent_is_due`), not a SQL limit; :meth:`sweep` passes no ``tenants`` because
        :func:`fair_share` picks among every tenant's due set."""
        now = self._clock.now()
        interval = self._interval()
        due: dict[TenantId, list[PendingCloseIntent]] = {}
        for row in self._corpus.pending_close_intents(tenants):
            if close_intent_is_due(
                now,
                interval_seconds=interval,
                attempt_count=row.intent.attempt_count,
                last_attempt_at=row.intent.last_attempt_at,
                resume_at=row.intent.resume_at,
            ):
                due.setdefault(row.tenant, []).append(row.intent)
        return due

    def _drain(
        self, tenant: TenantId, intents: Sequence[PendingCloseIntent], tally: CloseDrainTally
    ) -> TenantFault | None:
        """Drain ``intents`` in ``tenant``; its fault, if it met one. A closed tenant's refusal propagates."""
        try:
            self._tenant(tenant).drain(intents, tally)
        except (TenantClosed, UnknownTenant):
            raise
        except Exception as exc:
            _log.warning("close intent drain failed for a tenant", fault=repr(exc))
            return TenantFault.of(exc)
        return None
