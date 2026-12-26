"""Reconcile the packaged graph set against the store — ``winter hub graph sync``.

The edge half: load and inline each packaged ``graph.yaml`` and hand it with the stored definition to the
domain, which decides whether to mint or hold. Per-graph isolated and additive: nothing re-pins a chunk.
The packaged triage graph is reconciled under the name the tenant's ``default_graph`` setting holds, so a sync never
mints a second default graph beside the one the tenant ingests onto; a setting naming another packaged graph leaves that
graph as packaged.
Every open tenant reconciles through its own stores (:func:`reconcile_open_tenants`); a new tenant is
minted the set on its creation's transaction, by the mint its wiring registers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from structlog.contextvars import bound_contextvars

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.documents.codec import ConfigDecodeError, IConfigCodec
from winter_fleet.hub.domain.graph.authoring import GraphMintService, UnreadableDefinitionHeld
from winter_fleet.hub.domain.graph.legacy_run import translated
from winter_fleet.hub.domain.graph.model import GraphDoc, GraphParseError, IReadGraphRepository
from winter_fleet.hub.domain.graph.validation import GraphValidationError
from winter_fleet.hub.domain.urgency.settings import DEFAULT_GRAPH_NAME
from winter_fleet.hub.graphs import GraphFile, PackagedGraphs, renamed
from winter_fleet.hub.tenancy import TenantClosed, TenantId, UnknownTenant

_log = get_logger("winter_fleet.hub.graph_sync")


class GraphSyncStatus(StrEnum):
    """What reconciliation did with one packaged graph."""

    MINTED = "minted"
    UP_TO_DATE = "up-to-date"
    FAILED = "failed"


@domain_model
@dataclass(frozen=True)
class GraphSyncOutcome:
    """One packaged graph's reconciliation result — a row of the report.

    ``name`` is the authored name where one could be read, else the packaged directory
    name. ``detail`` explains a mint or a failure, and is ``None`` for up-to-date."""

    name: str
    status: GraphSyncStatus
    graph_id: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class GraphReconciliation:
    """The packaged graph set reconciled against the store, one report row per graph."""

    mint_service: GraphMintService
    graphs: IReadGraphRepository
    #: The YAML binding a definition is stored and re-read through.
    yaml: IConfigCodec
    #: The packaged graph set reconciled into the store.
    packaged: PackagedGraphs
    #: The reconciliation runs inside a transaction that already excludes every other writer of the graphs.
    exclusive: bool = False
    #: Reads the name the packaged triage graph is reconciled under — the tenant's ``default_graph`` setting. Read on
    #: every reconciliation, since this object outlives a change to the setting.
    default_name: Callable[[], str] = lambda: DEFAULT_GRAPH_NAME

    def outcomes(self) -> list[GraphSyncOutcome]:
        """Reconcile every packaged graph against the store; mint only what changed.

        Idempotent: a second run against an unchanged packaged set mints nothing. A ``default_graph`` naming another
        packaged graph leaves that graph its own definition: the triage graph is not reconciled over it, and has no
        row."""
        default_name = self.default_name()
        triage = self.packaged.default.path
        paths = self.packaged.paths
        if any(self._authored_name(path) == default_name for path in paths if path != triage):
            paths = [path for path in paths if path != triage]
        return [self._outcome(path, default_name) for path in paths]

    @staticmethod
    def _authored_name(path: Path) -> str | None:
        """The name a packaged graph gives itself; ``None`` when it does not load, which its own row reports."""
        try:
            return GraphFile(path).doc.name
        except (OSError, ValueError):
            return None

    def _outcome(self, path: Path, default_name: str) -> GraphSyncOutcome:
        """One packaged graph, with every failure mode folded into a report row.

        The load and the compare are separate ``try`` blocks: a graph that cannot be loaded
        has no authored name to report a validation failure under."""
        try:
            packaged = GraphFile(path)
            if path == self.packaged.default.path:
                definition = renamed(packaged.body, default_name, self.yaml)
                doc, definition_yaml = definition.doc, definition.yaml
            else:
                doc = packaged.doc
                definition_yaml = packaged.inlined_yaml(self.yaml)
        except (OSError, ValueError) as exc:
            _log.warning("packaged graph failed to load", path=str(path), error=str(exc))
            return GraphSyncOutcome(name=path.parent.name, status=GraphSyncStatus.FAILED, detail=str(exc))

        try:
            reconciled = self.mint_service.reconcile(
                doc, definition_yaml=definition_yaml, parse=self.parsed, exclusive=self.exclusive
            )
        except UnreadableDefinitionHeld as exc:
            _log.warning("retired graph held: its stored definition no longer parses", graph=doc.name)
            return GraphSyncOutcome(name=doc.name, status=GraphSyncStatus.FAILED, detail=str(exc))
        except GraphValidationError as exc:
            _log.warning("packaged graph failed validation", graph=doc.name, error=str(exc))
            return GraphSyncOutcome(name=doc.name, status=GraphSyncStatus.FAILED, detail="; ".join(exc.result.errors))

        graph = reconciled.graph
        if graph is None:
            return GraphSyncOutcome(name=doc.name, status=GraphSyncStatus.UP_TO_DATE)
        reason = (
            "packaged definition differs from the newest mint" if reconciled.had_prior_mint else "first of its name"
        )
        _log.info("graph minted by reconciliation", graph=doc.name, graph_id=graph.graph_id, reason=reason)
        return GraphSyncOutcome(name=doc.name, status=GraphSyncStatus.MINTED, graph_id=graph.graph_id, detail=reason)

    def parsed(self, stored: str | None, name: str) -> GraphDoc | None:
        """A stored definition re-parsed, or ``None`` when never minted or no longer parsing
        (:func:`~winter_fleet.hub.domain.graph.authoring.reconciliation_basis`). A stored ``run:`` reads as the
        action it named (:func:`~winter_fleet.hub.domain.graph.legacy_run.translated`)."""
        if stored is None:
            return None
        try:
            return translated(GraphDoc.of(self.yaml.decode(stored.encode("utf-8"))))
        except (ConfigDecodeError, GraphParseError) as exc:
            _log.warning("stored graph definition no longer parses", graph=name, error=str(exc))
            return None


@domain_model
@dataclass(frozen=True)
class TenantGraphOutcomes:
    """One tenant's reconciliation: the tenant, its name, and a report row per packaged graph."""

    tenant: TenantId
    name: str
    outcomes: list[GraphSyncOutcome]


def reconcile_open_tenants(
    open_tenants: Mapping[TenantId, str], reconciliation_of: Callable[[TenantId], GraphReconciliation]
) -> list[TenantGraphOutcomes]:
    """Reconcile the packaged set into each of ``open_tenants``, by id, through the reconciliation
    ``reconciliation_of`` opens over that tenant's own stores. A tenant closed since the set was read — before its
    stores open, or between their opening and a mint, which its closed tenant lock refuses — is passed over and left
    out of the answer; every later tenant still reconciles."""
    reports: list[TenantGraphOutcomes] = []
    for tenant, name in sorted(open_tenants.items()):
        with bound_contextvars(tenant_id=tenant):
            try:
                outcomes = reconciliation_of(tenant).outcomes()
            except (TenantClosed, UnknownTenant):
                _log.info("tenant closed during its graph sync; passed over")
                continue
        reports.append(TenantGraphOutcomes(tenant=tenant, name=name, outcomes=outcomes))
    return reports


class GraphReconciliations:
    """Each tenant's :class:`GraphReconciliation`, through the typed tenant accessor the process root binds over its
    tenant scopes once they are built; it refuses a tenant as that tenant's scope refuses."""

    def __init__(self) -> None:
        self._open: Callable[[TenantId], GraphReconciliation] | None = None

    def bind(self, open: Callable[[TenantId], GraphReconciliation]) -> None:
        self._open = open

    def __call__(self, tenant: TenantId) -> GraphReconciliation:
        assert self._open is not None  # bound by the process root before the process is handed out
        return self._open(tenant)
