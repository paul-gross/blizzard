"""SQLAlchemy adapter for the git-commit declaration repository seam (package-private)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func

from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.runner.leases.git_commit_declaration import DeclaredLeaseCommit, GitCommitDeclaration
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import IWriteGitCommitDeclarationRepository
from winter_fleet.runner.store.internal.transactions import connection_for, connection_in, read_in
from winter_fleet.runner.store.schema import git_commit_declarations
from winter_fleet.runner.store.scoped import RunnerStoreConnections
from winter_fleet.runner.transactions import LockedRunnerTransaction, RunnerReadTransaction

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "git_commit_declarations"

_log = get_logger("winter_fleet.runner.store")


class GitCommitDeclarationStore:
    """Read-write git-commit declaration adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def git_commit_declarations_for_lease(
        self, lease_id: str, *, transaction: RunnerReadTransaction | None = None
    ) -> dict[tuple[str, str], GitCommitDeclaration]:
        newest = (
            self._store.select(
                git_commit_declarations,
                git_commit_declarations.c.environment_id,
                git_commit_declarations.c.repo,
                func.max(git_commit_declarations.c.id).label("id"),
            )
            .where(git_commit_declarations.c.lease_id == lease_id)
            .group_by(git_commit_declarations.c.environment_id, git_commit_declarations.c.repo)
            .subquery()
        )
        stmt = self._store.select(
            git_commit_declarations,
            git_commit_declarations.c.environment_id,
            git_commit_declarations.c.repo,
            git_commit_declarations.c.branch,
            git_commit_declarations.c.commit,
        ).join(newest, git_commit_declarations.c.id == newest.c.id)
        with connection_in(self._store, transaction, "git_commit_declarations_for_lease") as conn:
            rows = conn.execute(stmt).all()
        return {
            (str(r.environment_id), str(r.repo)): GitCommitDeclaration(
                environment_id=str(r.environment_id),
                repo=str(r.repo),
                branch=str(r.branch),
                commit=str(r.commit),
            )
            for r in rows
        }

    def git_commit_declarations_for_leases(
        self, lease_ids: Sequence[str], *, transaction: RunnerReadTransaction | None = None
    ) -> dict[str, list[DeclaredLeaseCommit]]:
        if not lease_ids:
            return {}
        decl = git_commit_declarations
        result: dict[str, list[DeclaredLeaseCommit]] = {}
        with read_in(self._store, transaction, "git_commit_declarations_for_leases") as conn:
            for batch in id_batches(lease_ids):
                newest = (
                    self._store.select(decl, func.max(decl.c.id).label("id"))
                    .where(decl.c.lease_id.in_(batch))
                    .group_by(decl.c.lease_id, decl.c.environment_id, decl.c.repo)
                    .subquery()
                )
                stmt = (
                    self._store.select(
                        decl,
                        decl.c.lease_id,
                        decl.c.environment_id,
                        decl.c.repo,
                        decl.c.branch,
                        decl.c.commit,
                        decl.c.declared_at,
                    )
                    .join(newest, decl.c.id == newest.c.id)
                    .order_by(decl.c.lease_id, decl.c.environment_id, decl.c.repo)
                )
                for r in conn.execute(stmt):
                    result.setdefault(str(r.lease_id), []).append(
                        DeclaredLeaseCommit(
                            environment_id=str(r.environment_id),
                            repo=str(r.repo),
                            branch=str(r.branch),
                            commit=str(r.commit),
                            declared_at=r.declared_at,
                        )
                    )
        return result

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
        # Commits with the unit, never alone: the admission check and this insert are one lease-locked transaction.
        stmt = self._store.insert(git_commit_declarations).values(
            lease_id=lease_id,
            chunk_id=chunk_id,
            node_id=node_id,
            epoch=epoch,
            environment_id=environment_id,
            repo=repo,
            branch=branch,
            commit=commit,
            declared_at=declared_at,
        )
        connection_for(self._store, transaction, lease=lease_id).execute(stmt)
        _log.info("git-commit declaration recorded", lease_id=lease_id, repo=repo)


_git_commit_declaration_store_conforms: type[IWriteGitCommitDeclarationRepository] = GitCommitDeclarationStore
