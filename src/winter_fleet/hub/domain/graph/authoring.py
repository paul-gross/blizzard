"""Graph reification and the mint service.

A validated :class:`GraphDoc` is compiled into an immutable, id-carrying
:class:`Graph` (:class:`Reification`) and persisted (:class:`GraphMintService`); the
raw YAML is stored verbatim for audit and re-export. Validation errors reject the
mint (:class:`GraphValidationError`); warnings ride along on the minted graph."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.flags import Flags
from winter_fleet.foundation.ids import Id, IdPrefix
from winter_fleet.foundation.node_steps import JudgedBy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.graph.actions import HubActionCatalogue
from winter_fleet.hub.domain.graph.model import (
    RESERVED_TERMINAL,
    Choice,
    ChoiceDoc,
    Edge,
    Graph,
    GraphArtifact,
    GraphDoc,
    IWriteGraphRepository,
    Node,
    NodeDoc,
    graph_name_lock,
)
from winter_fleet.hub.domain.graph.validation import Validator, acts_on_hub_warnings, cross_graph_warnings
from winter_fleet.hub.domain.kernel.mark_icons import IWriteMarkIcons
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions, ReadTransaction, Transaction


class DefaultGraphRetired(Exception):
    """Every minted graph named ``name`` is retired.

    Distinct from "never minted", which still mints; this refuses to silently re-mint
    over an operator's deliberate brake."""

    def __init__(self, name: str) -> None:
        super().__init__(f"every graph named {name!r} is retired — re-enable one or mint a new one before ingesting")
        self.name = name


def resolve_default(name: str, *, enabled: Graph | None, any_minted: bool) -> Graph | None:
    """Which graph work ingested with none lands on: ``enabled``, the newest enabled mint of the
    default name, when there is one; ``None`` — mint the default — when no graph of the name was
    ever minted; and :class:`DefaultGraphRetired` when every mint of it is retired, rather than
    re-minting over an operator's deliberate brake."""
    if enabled is not None:
        return enabled
    if any_minted:
        raise DefaultGraphRetired(name)
    return None


class UnreadableDefinitionHeld(Exception):
    """The newest stored definition of a name no longer parses and every mint of it is retired.

    Nothing tells whether the offered definition changed, so minting could silently lift the brake."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"the newest stored definition of {name!r} no longer parses and every mint of the name is retired, "
            f"so nothing was minted — re-enable a mint (`winter hub graph enable <graph_id> --tenant <tenant_id>`) "
            f"and sync again, or mint the definition by hand (`winter hub graph mint <path> --tenant <tenant_id>`)"
        )
        self.name = name


def reconciliation_basis(
    name: str, *, minted: GraphDoc | None, unreadable: bool, every_mint_retired: bool
) -> GraphDoc | None:
    """What reconciliation compares a definition of ``name`` against: ``minted``, the parsed newest mint,
    ``None`` — which mints — when there is none or the stored side is ``unreadable``; and
    :class:`UnreadableDefinitionHeld` when it is unreadable and ``every_mint_retired``."""
    if unreadable and every_mint_retired:
        raise UnreadableDefinitionHeld(name)
    return minted


@domain_model
@dataclass(frozen=True)
class Reconciled:
    """What reconciling one definition did: ``graph`` is the fresh mint, ``None`` when the name was already up to
    date; ``had_prior_mint`` is whether the name had a stored mint when that was decided."""

    graph: Graph | None
    had_prior_mint: bool


@domain_model
@dataclass(frozen=True)
class Reification:
    """A validated authoring doc under compilation, with every id it needs already struck.

    :meth:`of` does the minting, so :attr:`graph` is pure and repeatable — one graph id, a
    node id per node, a choice id per (node, choice) position."""

    doc: GraphDoc
    graph_id: str
    node_ids: dict[str, str]
    choice_ids: dict[tuple[int, int], str]
    created_at: datetime

    @classmethod
    def of(cls, doc: GraphDoc, clock: IClock) -> Reification:
        return cls(
            doc=doc,
            graph_id=Id.mint(IdPrefix.GRAPH, clock).value,
            node_ids={node.name: Id.mint(IdPrefix.NODE, clock).value for node in doc.nodes},
            created_at=clock.now(),
            choice_ids={
                (index, position): Id.mint(IdPrefix.CHOICE, clock).value
                for index, nd in enumerate(doc.nodes)
                for position, _ in enumerate(cls._choice_docs(nd))
            },
        )

    @property
    def graph(self) -> Graph:
        """The compiled graph — fused choice/edge entries split into reified :class:`Choice`
        objects on the node and directed :class:`Edge` objects keyed by choice id."""
        return Graph(
            graph_id=self.graph_id,
            name=self.doc.name,
            entry_node_id=self.node_ids[self.doc.entry],
            nodes=[self._node(index, nd) for index, nd in enumerate(self.doc.nodes)],
            edges=[edge for index, nd in enumerate(self.doc.nodes) for edge in self._edges(index, nd)],
            created_at=self.created_at,
            # A session declaration mints no id: its authored name identifies
            # it, and dict insertion order is the only source of authored ordering.
            sessions=list(self.doc.sessions.values()),
            # A graph artifact mints no id either — its authored name identifies it, and
            # its ordinal is struck from dict insertion order.
            artifacts=[
                GraphArtifact(name=name, content=content, ordinal=ordinal)
                for ordinal, (name, content) in enumerate(self.doc.artifacts.items())
            ],
            mark=self.doc.mark.stored(),
            ends=self.doc.end_marks(),
        )

    @staticmethod
    def _choice_docs(nd: NodeDoc) -> list[ChoiceDoc]:
        return list(nd.judgement.choices) if nd.judgement is not None else []

    def _node(self, index: int, nd: NodeDoc) -> Node:
        return Node(
            node_id=self.node_ids[nd.name],
            graph_id=self.graph_id,
            name=nd.name,
            executor=nd.executor,
            mode=nd.mode,
            prompt=nd.prompt,
            checks=list(nd.checks),
            produces=nd.outputs(),
            session=nd.session,
            session_source=nd.session_source,
            judged_by=nd.judgement.by if nd.judgement is not None else JudgedBy.WORKER,
            retries_max=nd.retries_max,
            retries_exhausted=nd.retries_exhausted,
            judgement_prompt=nd.judgement.prompt if nd.judgement is not None else None,
            choices=[
                Choice(
                    choice_id=self.choice_ids[index, position],
                    name=choice.name,
                    description=choice.description or "",
                    requires_checks=choice.requires_checks,
                )
                for position, choice in enumerate(self._choice_docs(nd))
            ],
            bounce_cap=nd.bounce_cap,
            action=nd.action,
            action_args=dict(nd.action_args),
            poll_interval_seconds=nd.poll_interval_seconds,
            poll_timeout_seconds=nd.poll_timeout_seconds,
            stuck_after=nd.stuck_after,
            park_poll_floor_seconds=nd.park_poll_floor_seconds,
            action_timeout_seconds=nd.action_timeout_seconds,
            ci_reruns=nd.ci_reruns,
            nudges=nd.nudges,
            checks_cwd=nd.checks_cwd,
            checks_timeout=nd.checks_timeout,
            time_limit_seconds=nd.time_limit_seconds,
            mark=nd.mark.stored(),
            acts_on_hub=nd.acts_on_hub,
        )

    def _edges(self, index: int, nd: NodeDoc) -> list[Edge]:
        return [
            Edge(
                from_node_id=self.node_ids[nd.name],
                choice_id=self.choice_ids[index, position],
                to_node_name=choice.to or RESERVED_TERMINAL,
                prompt_addendum=choice.prompt_addendum,
                target_graph=choice.target_graph,
                model=choice.model,
            )
            for position, choice in enumerate(self._choice_docs(nd))
        ]


class DefaultGraphService:
    """Mint the configured default graph once, by name.

    Holds the :class:`GraphMintService` for :meth:`GraphMintService.prepared`, the write graph
    repository, and the unit of work the name-keyed decision runs in."""

    def __init__(
        self, *, mint: GraphMintService, graphs: IWriteGraphRepository, transactions: IHubTransactions
    ) -> None:
        self._mint = mint
        self._graphs = graphs
        self._transactions = transactions

    def ensure_default(self, doc: GraphDoc, *, definition_yaml: str) -> Graph:
        """Mint the configured default graph if no graph of its name has ever existed.

        Idempotent by name, and once under concurrency: the decision runs in a unit holding
        :func:`graph_name_lock` (``bzh:transaction-graduation``). A ``None`` from ``get_enabled_by_name`` is
        ambiguous, so :meth:`IReadGraphRepository.any_minted` disambiguates, pinned by
        tests/component/hub/api/test_graphs_lifecycle.py::test_retiring_every_version_of_the_default_graph_survives_a_restart"""
        existing = self._graphs.get_enabled_by_name(doc.name)
        if existing is not None:
            return existing  # an enabled graph of the name stands; nothing to decide under the lock
        graph, _ = self._mint.prepared(doc)
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[graph_name_lock(doc.name)])
            existing = self._graphs.get_enabled_by_name(doc.name, transaction=locked)
            any_minted = existing is None and self._graphs.any_minted(doc.name, transaction=locked)
            resolved = resolve_default(doc.name, enabled=existing, any_minted=any_minted)
            if resolved is not None:
                return resolved
            self._mint.persist(graph, doc, definition_yaml=definition_yaml, transaction=locked)
        return graph


class GraphMintService:
    """Validate, reify, and persist a graph with the icons its marks name, in one unit. The model refuses an invalid
    definition (:class:`~winter_fleet.hub.domain.graph.validation.GraphValidationError`) before anything persists."""

    def __init__(
        self,
        *,
        graphs: IWriteGraphRepository,
        icons: IWriteMarkIcons,
        clock: IClock,
        catalogue: HubActionCatalogue,
        transactions: IHubTransactions,
        flags: Flags,
    ) -> None:
        self._graphs = graphs
        self._icons = icons
        self._clock = clock
        self._catalogue = catalogue
        self._flags = flags
        self._transactions = transactions

    @property
    def graphs(self) -> IWriteGraphRepository:
        return self._graphs

    def mint(self, doc: GraphDoc, *, definition_yaml: str) -> tuple[Graph, list[str]]:
        graph, warnings = self.prepared(doc)
        with self._transactions.begin() as transaction:
            self.persist(graph, doc, definition_yaml=definition_yaml, transaction=transaction)
        return graph, warnings

    def persist(
        self, graph: Graph, doc: GraphDoc, *, definition_yaml: str, transaction: Transaction | None = None
    ) -> None:
        """Store ``graph``, reified from ``doc``, and the icons its marks name on one unit. ``transaction`` is ``None``
        only where the repositories already share one."""
        for icon in doc.icons():
            self._icons.hold(icon, transaction=transaction)
        self._graphs.mint(graph, definition_yaml=definition_yaml, at=graph.created_at, transaction=transaction)

    def prepared(self, doc: GraphDoc) -> tuple[Graph, list[str]]:
        """``doc`` validated and reified, with its warnings. The cross-graph reads resolve other
        graphs' names — a different aggregate — so they never run under a name lock."""
        result = Validator.of(doc, self._catalogue).require_valid()
        graph = Reification.of(doc, self._clock).graph
        enabled = self._graphs.enabled_names(graph.cross_graph_targets())
        return graph, [
            *result.warnings,
            *acts_on_hub_warnings(doc, agent_access=self._flags.on("agent-access")),
            *cross_graph_warnings(graph, enabled_names=enabled),
        ]

    def reconcile(
        self,
        doc: GraphDoc,
        *,
        definition_yaml: str,
        parse: Callable[[str | None, str], GraphDoc | None],
        exclusive: bool = False,
    ) -> Reconciled:
        """Mint ``doc`` only if it differs from the store's newest mint of its name, deciding under the name's lock.

        ``parse`` re-reads a stored definition (``None`` when never minted or no longer parsing), so the codec stays
        at the edge. Comparing *parsed* docs, not source YAML, makes "only if changed" correct.

        The decision reads the name's newest stored definition and whether any mint of it is enabled, so it runs
        twice, as :meth:`DefaultGraphService.ensure_default` does: an unlocked pass answers up to date or held
        without a lock or validation, so an unchanged definition is never validated; only a pass that says mint
        runs :meth:`prepared`, then opens a unit holding :func:`graph_name_lock` and decides again, so a retire that
        landed since the first read is honoured. Raises :class:`UnreadableDefinitionHeld` when the stored side no
        longer parses and every mint of the name is retired, and as :meth:`mint` does — an invalid graph is never
        skipped as "unchanged".

        ``exclusive`` is for a caller whose own transaction already excludes every other writer of the name — a new
        tenant's creation — so the first decision stands and no unit is opened."""
        mint, had_prior = self._decide(doc, parse, None)
        if not mint:
            return Reconciled(None, had_prior)
        graph, _ = self.prepared(doc)
        if exclusive:
            self.persist(graph, doc, definition_yaml=definition_yaml)
            return Reconciled(graph, had_prior)
        with self._transactions.begin() as transaction:
            locked = transaction.lock_set(keys=[graph_name_lock(doc.name)])
            mint, had_prior = self._decide(doc, parse, locked)
            if not mint:
                return Reconciled(None, had_prior)
            self.persist(graph, doc, definition_yaml=definition_yaml, transaction=locked)
        return Reconciled(graph, had_prior)

    def _decide(
        self, doc: GraphDoc, parse: Callable[[str | None, str], GraphDoc | None], transaction: ReadTransaction | None
    ) -> tuple[bool, bool]:
        """Whether ``doc`` should be minted, and whether its name has a stored mint — read in ``transaction``."""
        stored = self._graphs.newest_definition_yaml(doc.name, transaction=transaction)
        minted = parse(stored, doc.name)
        unreadable = stored is not None and minted is None
        basis = reconciliation_basis(
            doc.name,
            minted=minted,
            unreadable=unreadable,
            # The name has a stored mint here, so no enabled one means every mint is retired.
            every_mint_retired=unreadable
            and self._graphs.graph_id_of_enabled_name(doc.name, transaction=transaction) is None,
        )
        return doc.differs_from(basis), stored is not None
