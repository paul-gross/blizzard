"""Authorize a command snapshot against the currently admitted shell lease."""

from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.execution.auth.shell import ShellAdmission, ShellAttempt, ShellNotHeld
from winter_fleet.hub.domain.graph.model import DEFAULT_SHELL_TIMEOUT, IReadGraphRepository
from winter_fleet.hub.domain.kernel.transactions import IHubTransactions
from winter_fleet.hub.domain.projects.checks import CheckPlan, ProjectCheckResolver


class UnknownPlanChunk(Exception):
    """The chunk is not visible in this tenant."""


class CheckPlans:
    """Check ownership and capture repository targets under the same lock."""

    def __init__(
        self,
        *,
        records: IReadChunkRecordRepository,
        facts: IReadChunkFactsRepository,
        shell: ShellAdmission,
        graphs: IReadGraphRepository,
        resolver: ProjectCheckResolver,
        transactions: IHubTransactions,
    ) -> None:
        self._records = records
        self._facts = facts
        self._shell = shell
        self._graphs = graphs
        self._resolver = resolver
        self._transactions = transactions

    def resolve(self, chunk: Chunk, attempt: ShellAttempt) -> CheckPlan:
        chunk_id = chunk.chunk_id
        with self._transactions.begin() as unit:
            tx = unit.lock_chunks([chunk_id])
            current = self._records.get(chunk_id, transaction=tx)
            if current is None:
                raise UnknownPlanChunk
            facts = self._facts.load_facts(chunk_id, transaction=tx)
            if facts is None:
                raise ShellNotHeld
            graph = self._graphs.get_many([current.graph_id], transaction=tx).get(current.graph_id)
            node = self._shell.admit(chunk_id, attempt, facts, graph, tx)
            requested: dict[str, int] = {}
            for spec in node.shell_checks():
                requested.setdefault(spec.slug, spec.timeout)
            return self._resolver.resolve(
                chunk_id, current.project_id, requested, node.checks_timeout or DEFAULT_SHELL_TIMEOUT, tx
            )
