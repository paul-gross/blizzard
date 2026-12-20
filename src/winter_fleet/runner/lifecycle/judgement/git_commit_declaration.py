"""The worker git-commit declaration channel: a worker durably declares a
``git_commit``-kind artifact for a repo it touched, authorized by the lease token minted at its own
spawn, which the API edge checks. :meth:`GitCommitDeclarationService.declare` is the one place
the write happens (``bzh:controller-read-only``)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.crash import crashpoint
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.environments.repository import EnvBinding
from winter_fleet.runner.environments.workspaces import IWorkspaceProviders
from winter_fleet.runner.hub.outbound_buffer import IReadOutboundRepository
from winter_fleet.runner.leases.git_commit_declaration import (
    GitCommitDeclaration,
    GitCommitDeclarationUnknownRepo,
    IReadGitCommitDeclarationRepository,
)
from winter_fleet.runner.leases.worker_lease import WorkerLease
from winter_fleet.runner.transactions import IRunnerTransactions, LockedRunnerTransaction

__all__ = [
    "RIDES_NO_COMPLETION_NOTE",
    "DeclaredGitCommit",
    "GitCommitDeclarationService",
    "GitCommitScope",
    "IWriteGitCommitDeclarationRepository",
    "resolve_declaring_environment",
]

#: What a declaration against a closed lease says back: it lands, but no completion carries it.
RIDES_NO_COMPLETION_NOTE = (
    "this lease is closed (an open takeover names it), so the declaration is recorded but rides no completion"
)


def resolve_declaring_environment(chunk_id: str, bound_env_ids: Sequence[str], named: str | None) -> str:
    """The env a declaration belongs to: the named one (checked against the chunk's bound
    environments), or the sole bound one when the worker named none.

    Inference stops where it stops being unambiguous: with several bound envs, guessing
    would silently attribute a branch to the wrong environment, so it is refused."""
    if named is not None:
        if named not in bound_env_ids:
            raise GitCommitDeclarationUnknownRepo(
                f"chunk {chunk_id} does not hold environment {named!r} — it holds {sorted(bound_env_ids)}"
            )
        return named
    if len(bound_env_ids) == 1:
        return bound_env_ids[0]
    if not bound_env_ids:
        raise GitCommitDeclarationUnknownRepo(f"chunk {chunk_id} holds no environment to declare against")
    raise GitCommitDeclarationUnknownRepo(
        f"chunk {chunk_id} holds {sorted(bound_env_ids)} — pass `--env` to say which one this commit is from"
    )


@domain_model
@dataclass(frozen=True)
class DeclaredGitCommit:
    """What a landed declaration reports back: the environment it resolved to, and a note
    when it rides no completion."""

    environment_id: str
    note: str | None = None


@domain_model
@dataclass(frozen=True)
class GitCommitScope:
    """The authorized worker and its chunk's loaded environment bindings."""

    worker: WorkerLease
    bindings: tuple[EnvBinding, ...]


class IWriteGitCommitDeclarationRepository(IReadGitCommitDeclarationRepository, Protocol):
    """Read-write git-commit declaration store — held only by the domain."""

    def record_git_commit_declaration(
        self,
        *,
        lease_id: str,
        chunk_id: str,
        node_id: str,
        epoch: int,
        environment_id: str,
        repo: str,
        branch: str,
        commit: str,
        declared_at: datetime,
        transaction: LockedRunnerTransaction,
    ) -> None:
        """Append a worker's explicit git-commit declaration for ``repo`` in
        ``environment_id`` on ``transaction``, which locks the lease, durable when it commits, so it survives a
        ``kill -9`` before the collection reads it. Append-only: a later call for the
        same key is a correction, read back as the replacement, never merged."""
        ...


# Armed window: the declaration row is durable but the ``200`` has not returned; recovery owes nothing
# but durability. Swept by tests/crash/test_kill9_sweep.py (``bzh:crash-point-registry``).
_CP_DECLARE_COMMIT_AFTER_RECORD = crashpoint(
    "declare-commit.after-record.before-response",
    "runner recorded the git-commit declaration durably but has not returned 200 — a kill -9 here must not lose it",
)


class GitCommitDeclarationService:
    """Composition-root-wired: the write store, the host's workspaces, the
    outbound buffer (whether the lease's outcome is buffered), the unit opener, and the clock. The repo manifest of the
    provider of the workspace the environment's binding names says which repos the lease authorizes and is the one
    source of each origin later verified."""

    def __init__(
        self,
        store: IWriteGitCommitDeclarationRepository,
        clock: IClock,
        workspaces: IWorkspaceProviders,
        *,
        outbound: IReadOutboundRepository,
        transactions: IRunnerTransactions,
    ) -> None:
        self._store = store
        self._transactions = transactions
        self._clock = clock
        self._workspaces = workspaces
        self._outbound = outbound

    def declare(
        self,
        scope: GitCommitScope,
        *,
        repo: str,
        branch: str,
        commit: str,
        environment_id: str | None = None,
    ) -> DeclaredGitCommit:
        """Record a commit for the authorized worker and report its resolved environment.

        Repeating a ``(lease, env, repo)`` declaration corrects it (``bzh:facts-not-status``).
        """
        worker = scope.worker
        lease = worker.lease
        bindings = scope.bindings
        resolved_env = resolve_declaring_environment(
            lease.chunk_id, [binding.environment_id for binding in bindings], environment_id
        )
        workspace_id = next((b.workspace_id for b in bindings if b.environment_id == resolved_env), None)
        provider = self._workspaces.provider(workspace_id)
        declaration = GitCommitDeclaration(resolved_env, repo, branch, commit)
        known_repos = [r.name for r in provider.repos(resolved_env)] if provider is not None else []
        # The settled fact is read under the lease's lock, in the unit that inserts: a capture of the outcome either
        # commits first and refuses this declaration, or commits after it and carries it.
        with self._transactions.begin() as unit:
            transaction = unit.lock_set(leases=[lease.lease_id])
            record = declaration.declared_by(
                worker,
                known_repos=known_repos,
                settled=self._outbound.submission_buffered(lease.lease_id, transaction=transaction),
                at=self._clock.now(),
            )
            self._store.record_git_commit_declaration(
                lease_id=record.lease_id,
                chunk_id=record.chunk_id,
                node_id=record.node_id,
                epoch=record.epoch,
                environment_id=record.environment_id,
                repo=record.repo,
                branch=record.branch,
                commit=record.commit,
                declared_at=record.declared_at,
                transaction=transaction,
            )
        _CP_DECLARE_COMMIT_AFTER_RECORD.reached()
        return DeclaredGitCommit(
            environment_id=resolved_env, note=None if record.rides_completion else RIDES_NO_COMPLETION_NOTE
        )
