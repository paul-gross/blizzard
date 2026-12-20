"""``winter runner artifact create`` — ``POST /api/leases/{lease_id}/attachments``
plus its read-back counterpart ``GET``.

Token presentation is owned by ``src/winter_fleet/runner/api/lease_token.py``. ``404`` unknown/closed lease, ``403`` bad
token, ``409`` an open takeover's closed reference lease or an outcome already buffered, ``422`` empty content or
content the hub refuses for the format its graph owes the name (nothing is recorded)."""

from __future__ import annotations

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Request, status
from fastapi.exceptions import HTTPException

from winter_fleet.runner.api.hub_proxy import RELAYED_REFUSALS
from winter_fleet.runner.api.lease_scope import authorize_lease, authorize_worker_lease
from winter_fleet.runner.api.lease_token import presented_lease_token
from winter_fleet.runner.auth.tokens import IReadTokenRepository
from winter_fleet.runner.leases.operator_requests import IReadAttachmentRepository
from winter_fleet.runner.leases.record import IReadChunkLeaseRepository
from winter_fleet.runner.lifecycle.takeover import IReadTakeoverRepository
from winter_fleet.runner.operator.attachments import (
    AttachmentEmpty,
    AttachmentFormatRefused,
    AttachmentOnClosedLease,
    AttachmentService,
    AttachmentTooLate,
)
from winter_fleet.wire.attachments import (
    AttachmentRequest,
    AttachmentResponse,
    StagedAttachment,
)

router = APIRouter(prefix="/api", tags=["runner"])


@router.post(
    "/leases/{lease_id}/attachments",
    response_model=AttachmentResponse,
    status_code=status.HTTP_200_OK,
    responses=RELAYED_REFUSALS,
)
@inject_sync
def record_attachment(
    lease_id: str,
    request_body: AttachmentRequest,
    request: Request,
    service: FromDishka[AttachmentService],
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
) -> AttachmentResponse:
    """Record a worker's explicit artifact for ``request_body.name`` against its lease."""
    worker = authorize_worker_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    try:
        service.attach(worker, name=request_body.name, content=request_body.content)
    except (AttachmentEmpty, AttachmentFormatRefused) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    except (AttachmentOnClosedLease, AttachmentTooLate) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return AttachmentResponse(
        recorded=True,
        lease_id=lease_id,
        name=request_body.name,
        bytes=len(request_body.content.encode("utf-8")),
    )


@router.get("/leases/{lease_id}/attachments", response_model=list[StagedAttachment])
@inject_sync
def list_staged_attachments(
    lease_id: str,
    request: Request,
    lease_record: FromDishka[IReadChunkLeaseRepository],
    takeover: FromDishka[IReadTakeoverRepository],
    tokens: FromDishka[IReadTokenRepository],
    attachments: FromDishka[IReadAttachmentRepository],
) -> list[StagedAttachment]:
    """The lease's currently staged submissions — newest content per ``name``, not yet
    published into any envelope."""
    lease = authorize_lease(
        lease_id, presented_lease_token(request), lease_record=lease_record, takeover=takeover, tokens=tokens
    )
    staged = attachments.attachments_for_lease(lease.lease_id)
    return [StagedAttachment(name=name, content=content) for name, content in sorted(staged.items())]
