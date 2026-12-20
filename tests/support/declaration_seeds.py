"""Seed a lease's attachments and git-commit declarations the way production admits them — each inside a real
unit that locks the lease, since both write methods require one."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from typing import cast

from winter_fleet.runner.hub.outbound import COMPLETION_KIND, CompletionFacts
from winter_fleet.runner.leases.model import Lease
from winter_fleet.runner.leases.operator_requests import IWriteAttachmentRepository
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import IWriteGitCommitDeclarationRepository
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.node_steps.submissions import Completion
from winter_fleet.runner.transactions import IRunnerTransactions, LockedRunnerTransaction


@contextmanager
def lease_locked(transactions: IRunnerTransactions, lease_id: str) -> Generator[LockedRunnerTransaction, None, None]:
    """One unit of work that locks ``lease_id``."""
    with transactions.begin() as unit:
        yield unit.lock_set(leases=[lease_id])


def buffer_completion(ctx: LoopContext, lease: Lease, completion: Completion, *, at: datetime) -> int:
    """Buffer ``lease``'s completion in a unit that locks the lease, announced once it commits."""
    facts = CompletionFacts(ctx)
    with lease_locked(ctx.stores.transactions, lease.lease_id) as transaction:
        seq = facts.completion(lease, completion, at=at, transaction=transaction)
    facts.published(seq, COMPLETION_KIND, lease.chunk_id, lease.lease_id)
    return seq


def _opener(store: object, transactions: IRunnerTransactions | None) -> IRunnerTransactions:
    """The explicit opener, else the store itself — the test facade is both."""
    return transactions if transactions is not None else cast(IRunnerTransactions, store)


def seed_attachment(
    store: IWriteAttachmentRepository,
    *,
    transactions: IRunnerTransactions | None = None,
    lease_id: str,
    chunk_id: str,
    node_id: str,
    epoch: int,
    name: str,
    content: str,
    attached_at: datetime,
) -> None:
    """Record one attachment on a fresh unit locking ``lease_id``."""
    with lease_locked(_opener(store, transactions), lease_id) as transaction:
        store.record_attachment(
            lease_id=lease_id,
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            name=name,
            content=content,
            attached_at=attached_at,
            transaction=transaction,
        )


def seed_git_commit_declaration(
    store: IWriteGitCommitDeclarationRepository,
    *,
    transactions: IRunnerTransactions | None = None,
    lease_id: str,
    chunk_id: str,
    node_id: str,
    epoch: int,
    environment_id: str,
    repo: str,
    branch: str,
    commit: str,
    declared_at: datetime,
) -> None:
    """Record one git-commit declaration on a fresh unit locking ``lease_id``."""
    with lease_locked(_opener(store, transactions), lease_id) as transaction:
        store.record_git_commit_declaration(
            lease_id=lease_id,
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            environment_id=environment_id,
            repo=repo,
            branch=branch,
            commit=commit,
            declared_at=declared_at,
            transaction=transaction,
        )
