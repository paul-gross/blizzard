"""``winter runner artifact commit`` — ``POST /api/leases/{lease_id}/git-commits``.

A worker durably declares a ``git_commit`` artifact for a repo it touched, authorized by its inherited
lease token (presentation owned by ``src/winter_fleet/runner/api/lease_token.py``). ``404`` unknown lease, ``403``
bad token, ``400`` for a repo the lease does not hold, ``409`` once the outcome is buffered or the
standing refuses. A declaration against an open takeover's closed reference lease lands, riding no completion."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request, status
from fastapi.exceptions import HTTPException

from winter_fleet.runner.api.chunk_scope import resolved_git_commit_scope
from winter_fleet.runner.api.lease_scope import authorize_worker_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.environments.repository import IReadEnvironmentRepository
from winter_fleet.runner.leases.git_commit_declaration import (
    GitCommitDeclarationOnClosedLease,
    GitCommitDeclarationTooLate,
    GitCommitDeclarationUnknownRepo,
)
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.judgement.git_commit_declaration import GitCommitDeclarationService
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.wire.git_commits import GitCommitDeclarationRequest, GitCommitDeclarationResponse

router = APIRouter(prefix="/api", tags=["runner"])


@router.post(
    "/leases/{lease_id}/git-commits",
    response_model=GitCommitDeclarationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_200_OK,
)
@inject_sync
def record_git_commit_declaration(
    lease_id: str,
    request_body: GitCommitDeclarationRequest,
    request: Request,
    service: FromDishka[GitCommitDeclarationService],
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    environments: FromDishka[IReadEnvironmentRepository],
) -> GitCommitDeclarationResponse:
    """Record a worker's explicit git-commit declaration for ``request_body.repo`` against
    its lease."""
    worker = authorize_worker_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    scope = resolved_git_commit_scope(worker, environments)
    try:
        declared = service.declare(
            scope,
            repo=request_body.repo,
            branch=request_body.branch,
            commit=request_body.commit,
            environment_id=request_body.environment_id,
        )
    except GitCommitDeclarationUnknownRepo as exc:
        # 400, not a silent accept: the detail names the repos the lease does hold, so the
        # worker can re-run the verb correctly while it is still alive to do so.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (GitCommitDeclarationOnClosedLease, GitCommitDeclarationTooLate) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return GitCommitDeclarationResponse(
        recorded=True,
        lease_id=lease_id,
        repo=request_body.repo,
        environment_id=declared.environment_id,
        note=declared.note,
    )
